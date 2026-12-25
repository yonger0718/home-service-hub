"""Import batches without HTTP: preview, digest, confirmation, undo, retention, log lines. Invented data only."""

import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.import_batch import BrokerImportBatch, BrokerImportBatchItem
from app.models.portfolio import BrokerCashFlow, Transaction
from app.models.price_history import PriceHistory
from app.services import import_batch_service as service
from app.services import import_service
from app.services.broker_sync.locks import LedgerBusy
from app.services.quotes.fx_rate_service import RefreshResult
from tests.import_batch_helpers import (
    NOW, UNSUPPORTED, add_rates, add_trade, buy, csv, deposit, import_directly, ledger_counts, other_tables, sell,
)


def _post(db, *lines, now=NOW):
    return service.post_file(db, csv(*lines), "invented.csv", now=now)[0]


def _confirm(db, batch, *, now=NOW, digest=None, file_sha256=None):
    return service.confirm(
        db, batch.id, file_sha256=file_sha256 or batch.file_sha256, preview_digest=digest or batch.preview_digest,
        now=now,
    )


def _outcomes(batch):
    return [(row["row"], row["outcome"]) for row in batch.preview_rows]


def _refused(call, *args, **kwargs) -> service.BatchRefused:
    with pytest.raises(service.BatchRefused) as caught:
        call(*args, **kwargs)
    return caught.value


# --- preview ------------------------------------------------------------------------------------------------


def test_a_mixed_file_gives_every_row_one_outcome(db_session):
    add_rates(db_session)
    add_trade(db_session, date(2026, 3, 2))
    batch = _post(db_session, buy(), buy(symbol="YYYT"), deposit(), UNSUPPORTED, buy(quantity="four"))

    assert _outcomes(batch) == [(1, "duplicate"), (2, "new"), (3, "new"), (4, "flagged"), (5, "error")]
    assert [row["code"] for row in batch.preview_rows] == [None, None, None, "unsupported_row", "parse_error"]
    assert (batch.rows_new, batch.rows_duplicate, batch.rows_flagged, batch.rows_error, batch.rows_held) == (2, 1, 1, 1, 0)


def test_a_reshaped_fill_is_flagged_with_its_code(db_session):
    add_rates(db_session)
    add_trade(db_session, quantity="1")
    add_trade(db_session, quantity="3")
    batch = _post(db_session, buy(quantity="4"))
    assert [(r["outcome"], r["code"]) for r in batch.preview_rows] == [("flagged", "reshaped_fill")]


def test_a_cash_row_repeated_in_the_file_is_new_once_and_written_once(db_session):
    add_rates(db_session)
    batch = _post(db_session, deposit(), deposit())
    assert _outcomes(batch) == [(1, "new"), (2, "duplicate")]
    assert _confirm(db_session, batch).rows_written == 1


@pytest.mark.parametrize(
    "now, held_from",
    [
        (NOW, date(2026, 3, 10)),
        (datetime(2026, 3, 12, 2, 0, tzinfo=timezone.utc), date(2026, 3, 10)),   # still the 11th in New York
        (datetime(2026, 3, 14, 15, 0, tzinfo=timezone.utc), date(2026, 3, 12)),  # Saturday
        (datetime(2026, 3, 16, 15, 0, tzinfo=timezone.utc), date(2026, 3, 13)),  # Monday
        (datetime(2026, 4, 3, 15, 0, tzinfo=timezone.utc), date(2026, 4, 1)),    # Good Friday
    ],
)
def test_the_cutoff_is_the_market_day_before_the_latest_one(now, held_from):
    assert service.held_from_day(now) == held_from


def test_rows_of_the_two_most_recent_market_days_are_held(db_session):
    add_rates(db_session)
    batch = _post(db_session, buy("2026/3/9"), buy("2026/3/10"), buy("2026/3/11"))
    assert _outcomes(batch) == [(1, "new"), (2, "held"), (3, "held")]
    assert (batch.rows_held, batch.held_from) == (2, date(2026, 3, 10))
    assert (batch.coverage_start, batch.coverage_end) == (date(2026, 3, 9), date(2026, 3, 9))


def test_held_wins_over_every_other_outcome_of_a_recent_day(db_session):
    add_rates(db_session)
    add_trade(db_session, date(2026, 3, 10))
    batch = _post(db_session, buy("2026/3/10"), UNSUPPORTED.replace("2026/3/3", "2026/3/11"))
    assert [(r["outcome"], r["code"]) for r in batch.preview_rows] == [("held", None), ("held", None)]


def test_the_cutoff_and_the_digest_do_not_move_with_the_days(db_session):
    add_rates(db_session)
    lines = buy("2026/3/9"), buy("2026/3/10"), buy("2026/3/11")
    first = _post(db_session, *lines)
    digest, outcomes = first.preview_digest, _outcomes(first)

    again = _post(db_session, *lines, now=NOW + timedelta(days=2))
    assert again.id == first.id
    assert (again.preview_digest, _outcomes(again), again.held_from) == (digest, outcomes, date(2026, 3, 10))

    import_directly(db_session, buy("2026/3/9"))
    assert _post(db_session, *lines).preview_digest != digest


def test_a_day_outside_the_market_calendar_refuses_the_preview(db_session):
    refused = _refused(_post, db_session, buy(), now=datetime(2031, 3, 12, tzinfo=timezone.utc))
    assert (refused.code, refused.status) == ("calendar_not_covered", 422)
    assert "2031" in str(refused)
    assert db_session.query(BrokerImportBatch).count() == 0


def test_a_row_without_a_stored_rate_is_new_and_pending_until_the_confirmation_fetches_it(db_session, monkeypatch):
    calls = []

    def fetch(db, period):
        calls.append(period)
        add_rates(db)
        return RefreshResult(ok_count=1, skipped_count=0, errors=[])

    monkeypatch.setattr(import_service, "_fetch_fx_history", fetch)
    batch = _post(db_session, buy())
    assert (batch.rows_new, batch.preview_rows[0]["fx_pending"], calls) == (1, True, [])

    _confirm(db_session, batch)
    assert calls == ["6mo"]
    assert db_session.query(Transaction).one().fx_rate_to_twd == Decimal("30")
    assert batch.preview_rows[0]["fx_pending"] is False


def test_a_rate_that_cannot_be_found_leaves_everything_as_it_was(db_session):
    batch = _post(db_session, buy())
    assert _refused(_confirm, db_session, batch).code == "fx_missing"
    assert ledger_counts(db_session) == (0, 0)
    assert batch.state == "waiting"


# --- coverage -----------------------------------------------------------------------------------------------


def test_a_gap_after_the_ledgers_latest_day_is_warned_about_and_does_not_block(db_session):
    add_rates(db_session)
    add_trade(db_session, date(2026, 2, 10))
    batch = _post(db_session, buy("2026/2/20"), buy("2026/2/24"))
    assert batch.warnings == [{"code": "coverage_gap", "previous_end": "2026-02-10", "first_day": "2026-02-20"}]
    assert _confirm(db_session, batch).rows_written == 2


def test_an_overlap_or_a_duplicate_row_gives_no_warning(db_session):
    add_rates(db_session)
    add_trade(db_session, date(2026, 2, 10))
    db_session.add(BrokerCashFlow(
        broker="FIRSTRADE", date=date(2026, 1, 20), type="deposit", amount=Decimal("70"), currency="USD",
    ))
    db_session.commit()
    assert _post(db_session, buy("2026/2/10", symbol="YYYT")).warnings == []           # starts on the last day
    assert _post(db_session, buy("2026/2/10"), buy("2026/2/20")).warnings == []        # one row is known


def test_a_confirmed_batch_sets_the_previous_end_before_the_ledger_does(db_session):
    add_rates(db_session)
    _confirm(db_session, _post(db_session, buy("2026/2/5"), buy("2026/2/12")))
    add_trade(db_session, date(2026, 3, 5), symbol="XXXT")  # another way: no file covered it
    assert _post(db_session, buy("2026/2/20")).warnings[0]["previous_end"] == "2026-02-12"


def test_the_first_file_of_an_empty_ledger_has_nothing_to_connect_to(db_session):
    assert _post(db_session, buy()).warnings == []


# --- confirmation -------------------------------------------------------------------------------------------


def test_a_confirmation_writes_what_the_ordinary_import_writes(db_session):
    add_rates(db_session)
    lines = buy(), sell(), deposit()
    _confirm(db_session, _post(db_session, *lines))
    columns = [c.name for c in Transaction.__table__.columns if c.name not in ("id", "created_at", "updated_at")]

    def written():
        return (
            [[getattr(t, c) for c in columns] for t in db_session.query(Transaction).order_by(Transaction.id)],
            [(f.date, f.type, f.amount, f.currency, f.fx_rate_to_twd, f.note, f.import_fingerprint)
             for f in db_session.query(BrokerCashFlow)],
        )

    by_batch = written()
    db_session.query(Transaction).delete()
    db_session.query(BrokerCashFlow).delete()
    db_session.commit()
    import_directly(db_session, *lines)
    assert written() == by_batch


def test_every_written_row_is_recorded_as_an_item(db_session):
    add_rates(db_session)
    batch = _post(db_session, UNSUPPORTED, buy(), deposit())
    _confirm(db_session, batch)
    items = db_session.query(BrokerImportBatchItem).order_by(BrokerImportBatchItem.row_number).all()
    assert [(i.batch_id, i.row_number, bool(i.ledger_transaction_id), bool(i.ledger_cash_flow_id)) for i in items] == [
        (batch.id, 2, True, False), (batch.id, 3, False, True),
    ]
    assert batch.confirmed_at.replace(tzinfo=timezone.utc) == NOW


def test_a_late_row_the_database_refuses_leaves_nothing_behind(db_session):
    add_rates(db_session)
    batch = _post(db_session, buy(), deposit(), buy(symbol="YYYT", quantity="0"))  # the table wants quantity > 0
    assert batch.rows_new == 3
    before = other_tables(db_session)

    refused = _refused(_confirm, db_session, batch)

    assert (refused.code, refused.status) == ("write_failed", 409)
    assert "row 3 " in str(refused)  # the owner can find the row; its content is not in the message
    assert "YYYT" not in str(refused) and refused.__cause__ is None
    assert other_tables(db_session) == before
    assert (batch.state, db_session.query(BrokerImportBatchItem).count()) == ("waiting", 0)


def test_a_crash_after_the_last_row_leaves_nothing_behind(db_session, monkeypatch):
    add_rates(db_session)
    batch = _post(db_session, buy(), deposit())

    def crash(*_args):
        raise RuntimeError("x")

    monkeypatch.setattr(service, "_follow_up", crash)
    with pytest.raises(RuntimeError):
        _confirm(db_session, batch)
    assert ledger_counts(db_session) == (0, 0)
    assert (batch.state, db_session.query(BrokerImportBatchItem).count()) == ("waiting", 0)


def test_the_rows_are_written_under_the_ledger_lock(db_session, monkeypatch):
    add_rates(db_session)
    batch = _post(db_session, buy())
    seen = []

    def busy(db, *, cash_flows=False):
        seen.append((cash_flows, ledger_counts(db)))
        raise LedgerBusy("busy")

    monkeypatch.setattr(service, "lock_ledger_for_write", busy)
    assert _refused(_confirm, db_session, batch).code == "ledger_busy"
    assert seen == [(True, (0, 0))]


def test_a_trade_that_arrived_another_way_changes_the_preview(db_session):
    add_rates(db_session)
    batch = _post(db_session, buy(), buy(symbol="YYYT"))
    old = batch.preview_digest
    import_directly(db_session, buy())

    refused = _refused(_confirm, db_session, batch, digest=old)

    assert (refused.code, refused.batch.rows_new, refused.batch.state) == ("preview_changed", 1, "waiting")
    assert ledger_counts(db_session) == (1, 0)
    assert _confirm(db_session, refused.batch).rows_written == 1  # the new preview can be confirmed


def test_a_trade_that_arrives_while_the_rates_are_fetched_changes_the_preview(db_session, monkeypatch):
    """The preview is made again under the lock, not taken from before the fetch."""
    batch = _post(db_session, buy(), buy(symbol="YYYT"))

    def fetch(db, period):
        add_rates(db)
        add_trade(db)
        return RefreshResult(ok_count=1, skipped_count=0, errors=[])

    monkeypatch.setattr(import_service, "_fetch_fx_history", fetch)
    refused = _refused(_confirm, db_session, batch)
    assert (refused.code, refused.batch.rows_new) == ("preview_changed", 1)
    assert ledger_counts(db_session) == (1, 0)


def test_confirming_one_of_two_overlapping_batches_changes_the_other(db_session):
    add_rates(db_session)
    first = _post(db_session, buy(), buy(symbol="YYYT"))
    second = _post(db_session, buy(symbol="YYYT"), deposit())
    _confirm(db_session, first)

    refused = _refused(_confirm, db_session, second)

    assert (refused.code, refused.batch.rows_new, refused.batch.rows_duplicate) == ("preview_changed", 1, 1)
    assert ledger_counts(db_session) == (2, 0)


def test_a_wrong_digest_asks_no_rate_source(db_session, monkeypatch):
    batch = _post(db_session, buy())
    monkeypatch.setattr(import_service, "_fetch_fx_history", lambda *a: pytest.fail("asked"))
    assert _refused(_confirm, db_session, batch, digest="0" * 64).code == "preview_changed"


def test_another_file_hash_is_refused(db_session):
    batch = _post(db_session, buy())
    assert _refused(_confirm, db_session, batch, file_sha256="0" * 64).code == "file_mismatch"


def test_only_a_waiting_batch_can_be_confirmed_or_rejected(db_session):
    add_rates(db_session)
    batch = _post(db_session, buy())
    _confirm(db_session, batch)
    assert _refused(_confirm, db_session, batch).code == "not_waiting"
    assert _refused(service.reject, db_session, batch.id).code == "not_waiting"
    assert ledger_counts(db_session) == (1, 0)


# --- posting a file again -----------------------------------------------------------------------------------


def test_a_rejected_or_undone_file_starts_a_new_batch(db_session):
    add_rates(db_session)
    first = _post(db_session, buy())
    service.reject(db_session, first.id, now=NOW)
    second = _post(db_session, buy())
    _confirm(db_session, second)
    service.undo(db_session, second.id, confirm=service.review_undo(db_session, second.id).confirmation, now=NOW)
    third = _post(db_session, buy())
    assert len({first.id, second.id, third.id}) == 3
    assert [first.state, second.state, third.state] == ["rejected", "undone", "waiting"]


def test_the_same_file_posted_twice_at_once_stays_one_batch(db_session, monkeypatch):
    waiting = _post(db_session, buy())
    real, looks = service._open_batch, []

    def late(db, file_sha256):
        looks.append(1)
        return None if len(looks) == 1 else real(db, file_sha256)  # the first look came before the other insert

    monkeypatch.setattr(service, "_open_batch", late)
    batch, created = service.post_file(db_session, csv(buy()), "invented.csv", now=NOW)
    assert (batch.id, created, db_session.query(BrokerImportBatch).count()) == (waiting.id, False, 1)


# --- follow-up hints ---------------------------------------------------------------------------------------


def test_the_follow_up_names_the_earliest_written_day_and_the_held_days_without_a_close(db_session):
    add_rates(db_session)
    for day in (date(2026, 3, 5), date(2026, 3, 9)):
        db_session.add(PriceHistory(
            symbol="ZZZT", market="US", date=day, close=Decimal("11"), currency="USD", source="test"
        ))
    db_session.commit()
    batch = _post(db_session, buy("2026/3/5"), buy("2026/3/9", symbol="YYYT"), deposit("2026/3/2"))

    follow_up = _confirm(db_session, batch).follow_up

    assert follow_up.recalc_from == date(2026, 3, 2)  # the deposit changes the cash of every later day
    # 11:00 in New York on the 11th: the 10th is the last finished session. The 7th and 8th are a weekend.
    assert follow_up.closes_missing == [
        ("YYYT", date(2026, 3, 9)), ("YYYT", date(2026, 3, 10)), ("ZZZT", date(2026, 3, 6)), ("ZZZT", date(2026, 3, 10)),
    ]


def test_a_day_after_the_position_was_sold_needs_no_close(db_session):
    add_rates(db_session)
    batch = _post(db_session, buy("2026/3/3"), sell("2026/3/5"))

    follow_up = _confirm(db_session, batch).follow_up

    # Held at the close of the 3rd and the 4th; sold on the 5th. The 6th, 9th and 10th are market days without it.
    assert follow_up.closes_missing == [("ZZZT", date(2026, 3, 3)), ("ZZZT", date(2026, 3, 4))]


def test_a_confirmation_of_cash_rows_only_names_their_first_day_and_no_close(db_session):
    add_rates(db_session)
    follow_up = _confirm(db_session, _post(db_session, deposit("2026/3/3"), deposit("2026/3/2", amount="5.00"))).follow_up
    assert (follow_up.recalc_from, follow_up.closes_missing) == (date(2026, 3, 2), [])


def test_a_trade_older_than_the_calendar_is_written_and_its_closes_are_unknown(db_session):
    add_rates(db_session, first=date(2021, 3, 1), days=10)
    done = _confirm(db_session, _post(db_session, buy("2021/3/3")))
    assert (done.rows_written, done.follow_up.recalc_from, done.follow_up.closes_missing) == (1, date(2021, 3, 3), None)


# --- undo --------------------------------------------------------------------------------------------------


def _confirmed(db, *lines):
    add_rates(db)
    batch = _post(db, *lines)
    _confirm(db, batch)
    return batch


def test_an_untouched_batch_is_undone(db_session):
    add_trade(db_session, symbol="XXXT")
    batch = _confirmed(db_session, buy(), deposit())

    review = service.review_undo(db_session, batch.id)
    assert (review.rows, review.undone, batch.state, ledger_counts(db_session)) == (2, False, "confirmed", (2, 1))

    done = service.undo(db_session, batch.id, confirm=review.confirmation, now=NOW)
    assert (done.rows, done.undone, batch.state, ledger_counts(db_session)) == (2, True, "undone", (1, 0))


def test_a_wrong_value_undoes_nothing(db_session):
    batch = _confirmed(db_session, buy())
    assert _refused(service.undo, db_session, batch.id, confirm="0" * 12).code == "wrong_confirmation"
    assert (batch.state, ledger_counts(db_session)) == ("confirmed", (1, 0))


@pytest.mark.parametrize("change", ["edit_trade", "edit_flow", "delete"])
def test_a_changed_or_missing_row_stops_the_undo(db_session, change):
    batch = _confirmed(db_session, buy(), deposit())
    value = service.review_undo(db_session, batch.id).confirmation
    if change == "edit_trade":
        db_session.query(Transaction).one().price = Decimal("11.01")
    elif change == "edit_flow":
        db_session.query(BrokerCashFlow).one().note = "edited"
    else:
        db_session.delete(db_session.query(BrokerCashFlow).one())
    db_session.commit()
    before = other_tables(db_session)

    assert _refused(service.undo, db_session, batch.id, confirm=value).code == "row_changed"
    assert (batch.state, other_tables(db_session)) == ("confirmed", before)


def test_a_later_sale_of_what_the_batch_bought_stops_the_undo(db_session):
    batch = _confirmed(db_session, buy())
    value = service.review_undo(db_session, batch.id).confirmation
    add_trade(db_session, date(2026, 3, 5), type_="SELL")

    refused = _refused(service.undo, db_session, batch.id, confirm=value)
    assert refused.code == "ledger_guard" and "ZZZT" not in str(refused)
    assert (batch.state, ledger_counts(db_session)) == ("confirmed", (2, 0))


@pytest.mark.parametrize("later", [True, False])
def test_only_an_adjustment_written_after_the_batch_stops_the_undo(db_session, later):
    def adjust():
        add_trade(db_session, date(2026, 3, 6), quantity="0.0001", price="0", adjustment_kind="rounding_residue")

    if not later:
        adjust()
    batch = _confirmed(db_session, buy())
    if later:
        adjust()
        assert _refused(service.review_undo, db_session, batch.id).code == "adjustment_rests_on_batch"
    else:
        assert service.review_undo(db_session, batch.id).rows == 1


def test_a_batch_whose_record_lost_an_item_is_not_undone(db_session):
    batch = _confirmed(db_session, buy(), deposit())
    db_session.query(BrokerImportBatchItem).filter(BrokerImportBatchItem.row_number == 2).delete()
    db_session.commit()
    before = other_tables(db_session)

    for attempt in (
        lambda: service.review_undo(db_session, batch.id),
        lambda: service.undo(db_session, batch.id, confirm="0" * 12, now=NOW),
    ):
        refused = _refused(attempt)
        assert refused.code == "items_incomplete"
    assert other_tables(db_session) == before
    assert service.get_batch(db_session, batch.id).state == "confirmed"


def test_a_waiting_batch_has_nothing_to_undo(db_session):
    assert _refused(service.review_undo, db_session, _post(db_session, buy()).id).code == "not_confirmed"


# --- retention --------------------------------------------------------------------------------------------


def test_the_file_goes_after_the_retention_period_and_the_batch_stays(db_session, monkeypatch):
    monkeypatch.delenv(service.RETENTION_ENV, raising=False)
    confirmed = _confirmed(db_session, buy())
    rejected = _post(db_session, buy(symbol="YYYT"))
    service.reject(db_session, rejected.id, now=NOW + timedelta(days=2))
    waiting = _post(db_session, buy(symbol="XXXT"))

    assert service.purge_files(db_session, now=NOW + timedelta(days=30)) == 0
    assert service.purge_files(db_session, now=NOW + timedelta(days=31)) == 1
    db_session.expire_all()
    assert [b.file_bytes is None for b in (confirmed, rejected, waiting)] == [True, False, False]
    assert (confirmed.state, confirmed.rows_new) == ("confirmed", 1)
    assert [b.id for b in service.list_batches(db_session, state="confirmed")] == [confirmed.id]

    assert service.purge_files(db_session, now=NOW + timedelta(days=400)) == 1
    db_session.expire_all()
    assert waiting.file_bytes is not None

    # The undo needs the items, not the file.
    value = service.review_undo(db_session, confirmed.id).confirmation
    assert service.undo(db_session, confirmed.id, confirm=value, now=NOW).undone


def test_the_retention_setting_is_read_and_a_wrong_one_removes_nothing(db_session, monkeypatch):
    batch = _confirmed(db_session, buy())
    for wrong in ("-1", "thirty"):
        monkeypatch.setenv(service.RETENTION_ENV, wrong)
        with pytest.raises(ValueError):
            service.purge_files(db_session, now=NOW + timedelta(days=400))
    db_session.expire_all()
    assert batch.file_bytes is not None
    monkeypatch.setenv(service.RETENTION_ENV, "5")
    assert service.purge_files(db_session, now=NOW + timedelta(days=6)) == 1


# --- log lines ---------------------------------------------------------------------------------------------


def test_the_log_lines_carry_ids_states_and_counts_only(db_session, caplog):
    caplog.set_level(logging.INFO)
    batch = _confirmed(db_session, buy(quantity="4.3217", price="17.29"), deposit(amount="83.61"), UNSUPPORTED)
    _post(db_session, buy(symbol="YYYT"))
    other = _post(db_session, buy(symbol="YYYT"))
    service.reject(db_session, other.id, now=NOW)
    value = service.review_undo(db_session, batch.id).confirmation
    service.undo(db_session, batch.id, confirm=value, now=NOW)
    service.purge_files(db_session, now=NOW + timedelta(days=31), days=30)

    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("import_batch.")]
    assert [line.split()[0].removeprefix("import_batch.") for line in lines] == [
        "created", "confirmed", "created", "refreshed", "rejected", "undone", "purged",
    ]
    assert lines[1] == (
        f"import_batch.confirmed batch_id={batch.id} state=confirmed new=2 duplicate=0 held=0 flagged=1 error=0"
    )
    assert lines[5] == f"import_batch.undone batch_id={batch.id} state=undone removed=2"
    for private in ("ZZZT", "YYYT", "4.3217", "17.29", "83.61", "INVENTED", "invented.csv"):
        assert private not in caplog.text


def test_a_rate_that_cannot_be_stored_is_logged_by_the_kind_of_error(db_session, monkeypatch):
    """The rate fetch of a confirmation runs outside the batch's own error masking."""
    import pandas
    import structlog

    from app.services.quotes import fx_rate_service

    class Ticker:
        def __init__(self, _symbol):
            pass

        def history(self, **_kwargs):
            return pandas.DataFrame({"Close": [31.4159]}, index=pandas.to_datetime(["2026-03-02"]))

    def refuse(*_args, **_kwargs):
        raise IntegrityError("INSERT INTO fx_rates VALUES (:rate)", {"rate": "31.4159"}, Exception("duplicate 31.4159"))

    monkeypatch.setattr(fx_rate_service.yf, "Ticker", Ticker)
    monkeypatch.setattr(fx_rate_service, "_upsert_rate", refuse)
    # The suite switches the fetch off for every test; this one wants the real one, with the source faked above.
    monkeypatch.setattr(
        import_service, "_fetch_fx_history", lambda db, period: fx_rate_service.backfill_range(db, period=period)
    )
    batch = _post(db_session, buy())  # no rate stored

    with structlog.testing.capture_logs() as logs:
        refused = _refused(_confirm, db_session, batch)

    assert refused.code == "fx_missing"
    events = {entry["event"]: entry for entry in logs}
    assert events["quotes.fx_rate.backfill_skip"]["reason"] == "IntegrityError"
    assert events["import.fx_backfill"]["errors"] >= 1
    assert "31.4159" not in repr(logs) and "INSERT" not in repr(logs)
    assert ledger_counts(db_session) == (0, 0)


def test_a_database_error_is_logged_by_its_kind(db_session, caplog):
    add_rates(db_session)
    batch = _post(db_session, buy(quantity="0"))
    _refused(_confirm, db_session, batch)
    assert f"import_batch.database_error error={IntegrityError.__name__}" in caplog.text
    assert "ZZZT" not in caplog.text
