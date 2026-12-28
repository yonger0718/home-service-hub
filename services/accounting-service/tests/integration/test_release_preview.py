"""GET /splits/{group_id}/release-preview, what a release does to a confirmed statement, and the matches neither
route releases on an account with a settlement source.

The preview is the one read-only source of the 分開 confirm dialog: the members a release would fill, the statement
matches it would release, and the release's own refusals, before anything is written. A statement the owner confirmed
keeps its status, its total and the figures a bill is computed from when a match on it is released; it is flagged for
the next run, which may open a case. A match on a securities settlement or dividend line, or one that keeps an owner
record from being taken for a booked dividend, is refused: the next run would book or delete by itself.
The preview is one snapshot, and a confirmation releases only the list whose code it carries.
Fixtures are fictional."""

import json
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, event, func, select, text, update
from sqlalchemy.orm import sessionmaker

from app import auth
from app.models import AccountStatement, EntryGroup, LedgerEntry, SettlementBooking, StatementCoverage, StatementLine
from app.routers import splits as splits_router
from app.services import (
    coverage_service, entry_grouping, ledger_service, policy_service, reconciliation_actions, settings_service,
)
from app.services import reconciliation_service as rec
from app.services import stand_ins
from app.services.errors import CodedConflictError
from app.services.reconciliation_actions import engine
from tests.integration.settlement_fixtures import (  # noqa: F401  (portfolio_stub, policy_on are fixtures)
    AUG, bank_line, dividend_line, dividend_row, feed, policy_on, portfolio_stub, settle_line, settlement_bank,
    submit_bank,
)
from tests.integration.statement_fixtures import SEP, _active, _card, _cases, _line, _submit, run  # noqa: F401
from tests.integration.test_merge_release import (  # noqa: F401  (joined, printed_whole, written are fixtures)
    ANY_CODE, CONFIRM, DAY, _transfer_leg, code, confirming, entries, groups, invoice_on, joined, merge,
    printed_whole, refused, release, rescan, state, unconfirmed, written,
)
from tests.integration.test_reconciliation_actions_ledger import _apply


def preview(client, group_id, **kw):
    return client.get(f"/splits/{group_id}/release-preview", **kw)


@pytest.fixture
def statements_sent(pg_engine):
    """`with statements_sent() as sent:` lists every statement sent to the database inside the block, on any
    connection, SELECTs included (`written` leaves those out, so it cannot see a row lock)."""

    @contextmanager
    def recording():
        sent: list[str] = []

        def record(conn, cursor, statement, parameters, context, executemany):
            sent.append(" ".join(statement.split()).upper())

        event.listen(pg_engine, "before_cursor_execute", record)
        try:
            yield sent
        finally:
            event.remove(pg_engine, "before_cursor_execute", record)

    return recording


def filling(client, seed, db, **group) -> tuple[int, list[int], int]:
    """A group named 測試聚餐 / 測試餐廳 over four records: one with both of its own, one with a blank name, one
    without a merchant, one with neither. (group id, member ids, card id)."""
    card = _card(seed, db)
    rows = [seed.entry(card, "-300", day=DAY, name="測試午餐", merchant="測試小館"),
            seed.entry(card, "-120", day=DAY, name="  ", merchant="測試飲料店"),
            seed.entry(card, "-80", day=DAY, name="測試點心", merchant=None),
            seed.entry(card, "-50", day=DAY, name=None, merchant=None)]
    db.commit()
    ids, card_id = [row.id for row in rows], card.id
    fields = {"name": "測試聚餐", "merchant": "測試餐廳", "description": "測試說明", **group}
    group_id = merge(client, *ids, **fields).json()["group_id"]
    db.expire_all()
    return group_id, ids, card_id


def fills(ids) -> list[dict]:
    return [{"entry_id": ids[1], "fields": ["name"]}, {"entry_id": ids[2], "fields": ["merchant"]},
            {"entry_id": ids[3], "fields": ["name", "merchant"]}]


# --- the preview: what it answers, and that it only reads --------------------------------------------------------

def test_the_preview_lists_what_a_release_would_fill_and_only_reads(client, seed, db_session, statements_sent):
    group_id, ids, _ = filling(client, seed, db_session)
    before = state(db_session)

    with statements_sent() as sent:
        response = preview(client, group_id)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "group_id": group_id, "member_ids": ids, "name": "測試聚餐", "merchant": "測試餐廳",
        "description": "測試說明", "remergeable": True, "would_fill": fills(ids), "matches": None}
    assert sent and all(statement.startswith("SELECT") for statement in sent), sent
    assert not any(" FOR UPDATE" in statement or " FOR SHARE" in statement for statement in sent), sent
    assert state(db_session) == before


def test_a_release_fills_what_its_preview_listed(client, seed, db_session):
    group_id, ids, _ = filling(client, seed, db_session)
    shown = preview(client, group_id).json()

    answer = release(client, group_id).json()

    assert answer["filled"] == shown["would_fill"] == fills(ids)
    assert {key: answer[key] for key in ("group_id", "member_ids", "name", "merchant", "description", "remergeable")} \
        == {key: shown[key] for key in ("group_id", "member_ids", "name", "merchant", "description", "remergeable")}
    after = {row["id"]: (row["name"], row["merchant"]) for row in entries(db_session)}
    assert [after[i] for i in ids] == [("測試午餐", "測試小館"), ("測試聚餐", "測試飲料店"), ("測試點心", "測試餐廳"),
                                       ("測試聚餐", "測試餐廳")]


def test_the_preview_of_a_group_without_a_name_fills_nothing(client, seed, db_session):
    group_id, _, _ = filling(client, seed, db_session, name=None, merchant="  ")

    shown = preview(client, group_id).json()

    assert (shown["name"], shown["would_fill"], shown["matches"]) == (None, [], None)


def test_the_preview_says_when_no_merge_could_build_the_group_again(client, seed, db_session):
    card = _card(seed, db_session)
    dollars = seed.account("測試美元戶", currency="USD")
    group = seed.group(name="測試旅行")
    seed.entry(card, "-300", day=DAY, group_id=group.id)
    seed.entry(dollars, "-10", day=DAY, group_id=group.id)
    db_session.commit()
    group_id = group.id

    shown = preview(client, group_id).json()

    assert shown["remergeable"] is False
    assert release(client, group_id).json()["remergeable"] is False


def matched_group(client, seed, db, run, printed: str) -> dict:
    """A group whose release fills two members, with an automatic statement match in the way: `member` = the
    statement prints one member alone, `whole` = it prints the group as one line."""
    card = _card(seed, db)
    a = seed.entry(card, "-300", day=DAY, name=None, merchant="測試小館")
    b = seed.entry(card, "-280", day=DAY, name="測試飲料", merchant=None)
    db.commit()
    a_id, b_id, card_id = a.id, b.id, card.id
    group_id = merge(client, a_id, b_id, name="測試聚餐", merchant="測試餐廳").json()["group_id"]
    db.expire_all()
    stmt, (line,), _ = _submit(db, run, card, [_line(1, DAY, "測試餐廳", 300 if printed == "member" else 580)])
    assert len(_active(db, stmt.id)) == (1 if printed == "member" else 2)
    return {"group": group_id, "a": a_id, "b": b_id, "card": card_id, "statement": stmt.id, "line": line.id}


@pytest.mark.parametrize("printed", ["member", "whole"])
def test_the_preview_equals_what_the_confirmed_release_then_reports(client, seed, db_session, run, written, printed):
    """With nothing changing in between: `would_fill` is the release's `filled`, the previewed matches are its
    `released_matches`, and the unconfirmed release answers the same preview object (with `would_fill`)."""
    s = matched_group(client, seed, db_session, run, printed)
    before = state(db_session)

    with written() as sent:
        shown = preview(client, s["group"]).json()
        asked = unconfirmed(release(client, s["group"]))

    would_fill = [{"entry_id": s["a"], "fields": ["name"]}, {"entry_id": s["b"], "fields": ["merchant"]}]
    assert shown["would_fill"] == would_fill and shown["matches"] == asked
    assert asked["would_fill"] == would_fill and asked["count"] == 1
    assert sent == [] and state(db_session) == before

    answer = release(client, s["group"], confirmed=True).json()

    assert answer["filled"] == shown["would_fill"]
    assert answer["released_matches"] == [
        {"entry_id": row["entry_id"], "group_id": row["group_id"], "account_id": match["account_id"],
         "statement_id": match["statement_id"], "line_id": match["line_id"]}
        for match in shown["matches"]["matches"] for row in match["rows"]]
    assert len(answer["released_matches"]) == (1 if printed == "member" else 2)


# --- who may call what: the two writes are the owner's, the preview is any reader's ------------------------------

# the labels and scopes production configures (invented tokens): the app, the operator, the agent, the worker
TOKENS = ("spa:spa-token,ops:ops-token,hermes:hermes-token,worker:worker-token,viewer:viewer-token,adm:adm-token,"
          "half:half-token")
SCOPES = ("spa=legacy; ops=legacy,admin; hermes=read,propose,write; worker=ingest; viewer=read; "
          "adm=read,write,admin; half=read,admin")


def bearer(label: str) -> dict:
    return {"Authorization": f"Bearer {label}-token"}


@pytest.fixture
def labels(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, TOKENS)
    monkeypatch.setenv(auth.SCOPES_ENV, SCOPES)


def hermes_calls(s, merge_code=ANY_CODE, release_code=ANY_CODE) -> list[tuple[str, dict]]:
    """Merge and release, each plain, with the confirming parameter alone and with the confirming parameter and a
    code, as (path, request keywords)."""
    body, path = {"entry_ids": [s["a"], s["other"]]}, f"/splits/{s['group']}/release"
    return [("/splits/merge", {"json": body}), ("/splits/merge", {"json": body, "params": CONFIRM}),
            ("/splits/merge", {"json": body, "params": confirming(merge_code)}),
            (path, {}), (path, {"params": CONFIRM}), (path, {"params": confirming(release_code)})]


def codes(client, s, headers=None) -> tuple[str, str]:
    """The codes the owner's previews carry now: of the merge of `a` and `other`, and of the release of `group`."""
    asked = client.post("/splits/merge", json={"entry_ids": [s["a"], s["other"]]}, headers=headers)
    shown = preview(client, s["group"], headers=headers).json()
    return unconfirmed(asked)["confirm_token"], shown["matches"]["confirm_token"]


@pytest.fixture
def both_kinds(client, seed, db_session, run):
    """Two free records a merge would take (one of them matched by the run), and a group a release would take
    apart whose line the run matched: every call below would write something if it were let through."""
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY)
    other = seed.entry(card, "-90", day=DAY)
    c, d = seed.entry(card, "-200", day=DAY), seed.entry(card, "-150", day=DAY)
    db_session.commit()
    a_id, other_id, c_id, d_id = a.id, other.id, c.id, d.id
    group_id = merge(client, c_id, d_id).json()["group_id"]
    db_session.expire_all()
    stmt, _, _ = _submit(db_session, run, card, [_line(1, DAY, "測試商店", 90), _line(2, DAY, "測試餐廳", 350)])
    assert {c.entry_id for c in _active(db_session, stmt.id)} == {other_id, c_id, d_id}
    return {"a": a_id, "other": other_id, "group": group_id}


def test_the_agent_token_is_refused_on_both_writes_before_anything_is_read(client, db_session, both_kinds, labels,
                                                                         statements_sent):
    """`hermes` holds read, propose, write, as in production. Merge, release, each with the confirming
    parameter, and each with the confirming parameter and the very code the owner's preview carries: 403 `scope`,
    and not one statement reaches the database (no write, no row lock, no read)."""
    calls = hermes_calls(both_kinds, *codes(client, both_kinds, bearer("spa")))
    before = state(db_session)

    with statements_sent() as sent:
        answers = [client.post(path, headers=bearer("hermes"), **kw) for path, kw in calls]

    assert [(r.status_code, r.json()["message"]) for r in answers] == [(403, "scope")] * 6
    assert sent == []
    assert state(db_session) == before


JSON = {"Content-Type": "application/json"}
UNREADABLE = {
    "truncated": {"content": b'{"entry_ids": [1,', "headers": JSON},
    "empty": {"content": b"", "headers": JSON},
    "no_body": {},
    "not_json": {"content": b"entry_ids=1&entry_ids=2", "headers": {"Content-Type": "text/plain"}},
    "wrong_shape": {"json": {"entry_ids": "not-a-list"}},
    "wrong_encoding": {"content": b"\xff\xfe{", "headers": JSON},
}


def sent_with(client, label, path, request):
    return client.post(path, **{**request, "headers": {**bearer(label), **request.get("headers", {})}})


@pytest.mark.parametrize("label", ["hermes", "viewer", "worker", "half"])
@pytest.mark.parametrize("body", list(UNREADABLE))
def test_a_token_without_the_scopes_is_refused_before_the_body_is_read(client, labels, statements_sent, label, body):
    """Whatever the body is (cut off, empty, absent, not JSON, JSON of the wrong shape, not even text), a token
    without the owner's scope is answered 403 `scope` on both routes, never 422, and nothing reaches the database.
    `half` holds `admin` without `write`: the router's own scope is checked up front as well."""
    with statements_sent() as sent:
        answers = [sent_with(client, label, path, UNREADABLE[body])
                   for path in ("/splits/merge", "/splits/999999/release")]

    assert [(r.status_code, r.json()["message"]) for r in answers] == [(403, "scope")] * 2
    assert sent == []


@pytest.mark.parametrize("label", ["spa", "ops", "adm"])
@pytest.mark.parametrize("body", list(UNREADABLE))
def test_the_owner_is_told_what_is_wrong_with_the_body(client, labels, label, body):
    """The same bodies from a token that may call the routes: the merge answers 422 (400 for bytes that are no
    text at all), so the 403 above is the scope's and not the body's; the release, which has no body, answers
    for its group."""
    merged = sent_with(client, label, "/splits/merge", UNREADABLE[body])
    released = sent_with(client, label, "/splits/999999/release", UNREADABLE[body])

    assert (merged.status_code, released.status_code) == (400 if body == "wrong_encoding" else 422, 404)


def test_no_token_at_all_is_401_whatever_the_body_is(client, labels):
    answers = [client.post("/splits/merge", **UNREADABLE["truncated"]), client.post("/splits/999999/release")]

    assert [r.status_code for r in answers] == [401, 401]


def test_the_two_writes_are_the_only_routes_of_their_class(client):
    """Both owner routes run their scope checks ahead of the request body (`OwnerRoute`); no other route of the
    app is registered that way by accident."""
    from app.main import app

    found = sorted((sorted(route.methods), route.path) for route in app.routes
                   if isinstance(route, splits_router.OwnerRoute))

    assert found == [(["POST"], "/splits/merge"), (["POST"], "/splits/{group_id}/release")]


@pytest.mark.parametrize("label", ["viewer", "worker"])
def test_other_tokens_without_the_admin_scope_are_refused_too(client, db_session, both_kinds, labels, written, label):
    before = state(db_session)

    with written() as sent:
        answers = [client.post(path, headers=bearer(label), **kw) for path, kw in hermes_calls(both_kinds)]

    assert [r.status_code for r in answers] == [403] * 6
    assert sent == [] and state(db_session) == before


@pytest.mark.parametrize("label", ["spa", "ops", "adm"])
def test_the_app_and_admin_tokens_merge_and_release(client, db_session, both_kinds, labels, label):
    """The app's token (`legacy`), the operator's (`legacy,admin`) and a scoped admin token do all four."""
    s = both_kinds
    headers = bearer(label)
    body = {"entry_ids": [s["a"], s["other"]]}

    merge_code, release_code = codes(client, s, headers)  # each asks first
    merged = client.post("/splits/merge", json=body, params=confirming(merge_code), headers=headers)
    assert merged.status_code == 201, merged.text
    assert client.post(f"/splits/{s['group']}/release", headers=headers).status_code == 409  # asks first
    released = client.post(f"/splits/{s['group']}/release", params=confirming(release_code), headers=headers)
    assert released.status_code == 200, released.text
    assert [g[0] for g in groups(db_session)] == [merged.json()["group_id"]]


def test_the_preview_is_open_to_every_reader(client, db_session, both_kinds, labels, written):
    """Read is enough for the preview, also for the tokens the release refuses; the worker's ingest scope and no
    token at all are not."""
    group_id = both_kinds["group"]
    before = state(db_session)

    with written() as sent:
        answers = {label: preview(client, group_id, headers=bearer(label)).status_code
                   for label in ("spa", "ops", "adm", "hermes", "viewer", "worker")}
        anonymous = preview(client, group_id).status_code

    assert answers == {"spa": 200, "ops": 200, "adm": 200, "hermes": 200, "viewer": 200, "worker": 403}
    assert anonymous == 401
    assert sent == [] and state(db_session) == before


def _other_kind(client, seed, db, request):
    card = _card(seed, db)
    group = seed.group(kind="installment")
    seed.entry(card, "-100", day=DAY, group_id=group.id)
    seed.entry(card, "-100", day=DAY, group_id=group.id)
    return group.id


def _scheduled(client, seed, db, request):
    card = _card(seed, db)
    group = seed.group()
    a = seed.entry(card, "-90", day=DAY, group_id=group.id)
    seed.entry(card, "-10", day=DAY, group_id=group.id)
    definition = seed.definition([seed.line("expense", card, "90")], name="測試訂閱")
    seed.instance(definition, 1, DAY, status="posted", entries=[a])
    return group.id


def _with_transfer(client, seed, db, request):
    card = _card(seed, db)
    group = seed.group(name="測試匯入組")
    seed.entry(card, "-300", day=DAY, group_id=group.id)
    _transfer_leg(seed, db, card).group_id = group.id
    return group.id


def _invoiced(client, seed, db, request):
    request.getfixturevalue("monkeypatch").setenv(auth.FEATURE_ENV, "true")
    card = _card(seed, db)
    a, b = seed.entry(card, "-300", day=DAY), seed.entry(card, "-120", day=DAY)
    db.commit()
    group_id = merge(client, a.id, b.id).json()["group_id"]
    invoice_on(db, group_id=group_id)
    return group_id


def _imported(client, seed, db, request):
    card = _card(seed, db)
    group = seed.group(name="測試匯入組", moze_id="0000-G1")
    seed.entry(card, "-300", day=DAY, group_id=group.id, source="moze_backup", moze_id="0000-M1")
    seed.entry(card, "-200", day=DAY, group_id=group.id, source="moze_backup", moze_id="0000-M2")
    return group.id


def _owner_matched(client, seed, db, request):
    return request.getfixturevalue("joined")["group"]


@pytest.mark.parametrize("make, status, code", [
    (lambda *a: 999999, 404, None),
    (_other_kind, 404, None),
    (_scheduled, 409, "group_scheduled"),
    (_with_transfer, 409, "not_releasable"),
    (_invoiced, 409, "invoice_linked"),
    (_imported, 409, "locked_until_cutover"),
    (_owner_matched, 409, "statement_matched"),
], ids=["unknown", "other_kind", "scheduled", "transfer", "invoice", "cutover", "owner_match"])
def test_the_preview_refuses_as_the_release_does(client, seed, db_session, request, written, make, status, code):
    """Every refusal of the release is the preview's, with the same status and the same message."""
    group_id = make(client, seed, db_session, request)
    db_session.commit()
    before = state(db_session)

    with written() as sent:
        shown = preview(client, group_id)
        posted = release(client, group_id)

    assert (shown.status_code, shown.json()["message"]) == (posted.status_code, posted.json()["message"])
    assert shown.status_code == status
    assert code is None or shown.json()["message"].split(":")[0] == code
    assert sent == [] and state(db_session) == before


# --- one snapshot: the preview is the state at one moment, whatever commits while it reads ---------------------
# The preview takes no lock and its reads are separate statements. Under READ COMMITTED each of them would see what
# was committed when it ran; the preview runs REPEATABLE READ, READ ONLY, so all of them see what was committed
# when the first one ran. `meanwhile` commits a change on another connection in the middle of the preview's reads.

@pytest.fixture
def meanwhile(pg_engine, monkeypatch):
    """`meanwhile(change)`: when the preview has read the group row and is about to read its members, run
    `change(session)` on another connection and commit it. Returns what the preview's own transaction said about
    itself at that point: (isolation level, read only)."""
    seen = []

    def install(change):
        real = entry_grouping._group_rows

        def racing(db, group_id, *, lock):
            if not seen:
                seen.append((db.scalar(text("select current_setting('transaction_isolation')")),
                             db.scalar(text("select current_setting('transaction_read_only')"))))
                other = sessionmaker(bind=pg_engine, autoflush=False)()
                try:
                    change(other)
                    other.commit()
                finally:
                    other.close()
            return real(db, group_id, lock=lock)

        monkeypatch.setattr(entry_grouping, "_group_rows", racing)
        return seen

    return install


def renamed_and_filled(group_id, entry_id):
    """The change of the review: the split is rewritten with the same members, a new name for the group and a
    name on a member that had none."""
    def change(other):
        other.execute(update(EntryGroup).where(EntryGroup.id == group_id).values(name="測試改名"))
        other.execute(update(LedgerEntry).where(LedgerEntry.id == entry_id).values(name="測試補名"))
    return change


def test_the_preview_is_one_picture_when_the_group_is_rewritten_while_it_is_read(client, seed, db_session,
                                                                                meanwhile):
    """The group row is read first, the members after it. A rewrite that commits in between keeps the member ids
    and changes the group's name and a member's blank name. The preview answers the state before the rewrite, in
    whole: the old group name with the members as they were; the next preview answers the state after it."""
    group_id, ids, _ = filling(client, seed, db_session)
    seen = meanwhile(renamed_and_filled(group_id, ids[3]))

    first = preview(client, group_id)
    second = preview(client, group_id)

    assert seen == [("repeatable read", "on")]
    assert first.status_code == 200, first.text
    assert (first.json()["name"], first.json()["would_fill"]) == ("測試聚餐", fills(ids))
    assert (second.json()["name"], second.json()["would_fill"]) == ("測試改名", [
        {"entry_id": ids[1], "fields": ["name"]}, {"entry_id": ids[2], "fields": ["merchant"]},
        {"entry_id": ids[3], "fields": ["merchant"]}])


def test_without_the_snapshot_the_same_rewrite_gives_a_picture_that_never_existed(client, seed, db_session,
                                                                                 meanwhile, monkeypatch):
    """The counter-example, so the test above is known to interleave: with the snapshot switched off the same
    rewrite gives the old group name beside the member's new name, a state no transaction ever committed."""
    group_id, ids, _ = filling(client, seed, db_session)
    monkeypatch.setattr(entry_grouping, "_one_snapshot", lambda db: None)
    seen = meanwhile(renamed_and_filled(group_id, ids[3]))

    mixed = preview(client, group_id).json()

    assert seen == [("read committed", "off")]
    assert mixed["name"] == "測試聚餐"  # the group as it was before the rewrite …
    assert mixed["would_fill"][2] == {"entry_id": ids[3], "fields": ["merchant"]}  # … the member as it is after


@pytest.fixture
def unmatched_yet(client, seed, db_session, run):
    """A group the statement prints as one line, whose match was released: the next run matches it again."""
    s = matched_group(client, seed, db_session, run, "whole")
    statement = db_session.get(AccountStatement, s["statement"])
    coverage_service.release_line(db_session, statement, s["line"], reason="test")
    statement.needs_recheck = True
    db_session.commit()
    assert _active(db_session, s["statement"]) == []
    return s


def test_a_match_that_lands_while_the_preview_reads_is_not_in_it(client, db_session, unmatched_yet, meanwhile):
    """The run matches the group's line after the preview read the group and before it reads the matches. The
    preview answers the state before the run: no match in the way, so no code. The next one lists the match, and
    the release asks for exactly that list."""
    s = unmatched_yet
    seen = meanwhile(lambda other: rec.reconcile(other, s["statement"]))

    first = preview(client, s["group"]).json()
    second = preview(client, s["group"]).json()

    assert seen == [("repeatable read", "on")]
    assert first["matches"] is None and len(first["would_fill"]) == 2
    assert second["matches"]["count"] == 1 and second["would_fill"] == first["would_fill"]
    assert unconfirmed(release(client, s["group"])) == second["matches"]


def test_without_the_snapshot_the_late_match_is_listed_beside_the_earlier_members(client, db_session, unmatched_yet,
                                                                                 meanwhile, monkeypatch):
    """The counter-example for the test above: read committed, the same preview already lists the match."""
    s = unmatched_yet
    monkeypatch.setattr(entry_grouping, "_one_snapshot", lambda db: None)
    meanwhile(lambda other: rec.reconcile(other, s["statement"]))

    assert preview(client, s["group"]).json()["matches"]["count"] == 1


def test_a_release_that_commits_while_the_preview_reads_is_not_in_it(client, seed, db_session, meanwhile):
    """The group is released by another call in the middle of the preview's reads: the preview still answers the
    group as it was, in whole (it no longer answers `retry` for this); asked again, the group is gone."""
    group_id, ids, _ = filling(client, seed, db_session)
    meanwhile(lambda other: entry_grouping.release_group(other, group_id))

    first = preview(client, group_id)

    assert first.status_code == 200, first.text
    assert (first.json()["member_ids"], first.json()["would_fill"]) == (ids, fills(ids))
    assert preview(client, group_id).status_code == 404
    assert groups(db_session) == []


def test_the_snapshot_settings_do_not_stay_on_the_connection(client, seed, db_session, pg_engine):
    """One connection, used by the preview and then by the next request: it is back to read committed and
    writable, and the release that follows goes through on it."""
    group_id, _, _ = filling(client, seed, db_session)
    single = create_engine(pg_engine.url, pool_size=1, max_overflow=0)
    try:
        with sessionmaker(bind=single, autoflush=False)() as first:
            shown = entry_grouping.preview_release(first, group_id)
            inside = first.execute(text(
                "select pg_backend_pid(), current_setting('transaction_isolation'), "
                "current_setting('transaction_read_only')")).one()
        with sessionmaker(bind=single, autoflush=False)() as second:
            after = second.execute(text(
                "select pg_backend_pid(), current_setting('transaction_isolation'), "
                "current_setting('transaction_read_only')")).one()
            answer = entry_grouping.release_group(second, group_id)
            second.commit()
    finally:
        single.dispose()

    assert tuple(inside)[1:] == ("repeatable read", "on") and tuple(after)[1:] == ("read committed", "off")
    assert inside[0] == after[0]  # the same connection
    assert answer.filled == shown["would_fill"] and groups(db_session) == []


def test_a_preview_that_cannot_have_its_snapshot_answers_retry(client, seed, db_session):
    """A session whose transaction has already begun at read committed cannot be switched: no preview is put
    together from it."""
    group_id, _, _ = filling(client, seed, db_session)
    db_session.execute(text("select 1"))

    with pytest.raises(CodedConflictError) as refusal:
        entry_grouping.preview_release(db_session, group_id)

    assert refusal.value.code == "retry"


# --- the confirmation code: only the list the owner saw is released ----------------------------------------------

@pytest.fixture
def listed(client, seed, db_session, run):
    """`both_kinds` with one more lone record the run matched (`spare`), and the ids of the three matched lines:
    a merge of `a` and `other` previews the 90's line, a release of `group` the 350's."""
    card = _card(seed, db_session)
    a, other, spare = (seed.entry(card, amount, day=DAY) for amount in ("-300", "-90", "-40"))
    c, d = seed.entry(card, "-200", day=DAY), seed.entry(card, "-150", day=DAY)
    db_session.commit()
    ids = {"a": a.id, "other": other.id, "spare": spare.id, "c": c.id, "d": d.id, "card": card.id}
    group_id = merge(client, ids["c"], ids["d"]).json()["group_id"]
    db_session.expire_all()
    stmt, lines, _ = _submit(db_session, run, card, [
        _line(1, DAY, "測試商店", 90), _line(2, DAY, "測試餐廳", 350), _line(3, DAY, "測試超商", 40)])
    assert {c.entry_id for c in _active(db_session, stmt.id)} == {ids["other"], ids["spare"], ids["c"], ids["d"]}
    return {**ids, "group": group_id, "statement": stmt.id, "lines": [line.id for line in lines]}


def ask(client, s, route) -> dict:
    """The owner's preview: the 409 of the plain call."""
    if route == "merge":
        return unconfirmed(client.post("/splits/merge", json={"entry_ids": [s["a"], s["other"]]}))
    return unconfirmed(client.post(f"/splits/{s['group']}/release"))


def confirm_with(client, s, route, token, **params):
    query = {**confirming(token), **params}
    if route == "merge":
        return client.post("/splits/merge", json={"entry_ids": [s["a"], s["other"]]}, params=query)
    return client.post(f"/splits/{s['group']}/release", params=query)


def elsewhere(pg_engine, change):
    """Commit `change(session)` on another connection, as another request would."""
    with sessionmaker(bind=pg_engine, autoflush=False)() as other:
        change(other)
        other.commit()


def expected_code(s, route, *rows) -> str:
    """The code of this merge / release for the `(line index, entry key, in the group)` rows given."""
    listed_rows = [(s["statement"], s["lines"][line], s[entry], s["group"] if grouped else 0)
                   for line, entry, grouped in rows]
    if route == "merge":
        return code("merge", sorted([s["a"], s["other"]]), listed_rows)
    return code("release", s["group"], listed_rows)


PREVIEWED = {"merge": [(0, "other", False)], "release": [(1, "c", True), (1, "d", True)]}


@pytest.mark.parametrize("route", ["merge", "release"])
def test_the_previews_code_confirms_exactly_the_previewed_list(client, db_session, listed, route):
    s = listed
    shown = ask(client, s, route)

    answer = confirm_with(client, s, route, shown["confirm_token"])

    assert answer.status_code in (200, 201), answer.text
    assert (shown["changed"], shown["confirm_token"]) == (False, expected_code(s, route, *PREVIEWED[route]))
    assert answer.json()["released_matches"] == [
        {"entry_id": row["entry_id"], "group_id": row["group_id"], "account_id": match["account_id"],
         "statement_id": match["statement_id"], "line_id": match["line_id"]}
        for match in shown["matches"] for row in match["rows"]]
    still = {c.entry_id for c in _active(db_session, s["statement"])}
    assert still == ({s["spare"], s["c"], s["d"]} if route == "merge" else {s["other"], s["spare"]})


def wrong_codes(s, route, right: str) -> dict:
    other_route = "release" if route == "merge" else "merge"
    return {
        "missing": None, "empty": "", "not_a_code": "not-a-code", "code_of_nothing": ANY_CODE,
        "upper_case": right.upper(), "cut_short": right[:-1], "padded": right + " ",
        "other_operation": expected_code(s, other_route, *PREVIEWED[route]),
        "other_target": (code("merge", sorted([s["other"], s["spare"]]),
                              [(s["statement"], s["lines"][0], s["other"], 0)])
                         if route == "merge" else
                         code("release", s["group"] + 1, [(s["statement"], s["lines"][1], s[entry], s["group"])
                                                          for entry in ("c", "d")])),
        "other_list": expected_code(s, route, (2, "spare", False)),
    }


@pytest.mark.parametrize("route", ["merge", "release"])
@pytest.mark.parametrize("kind", ["missing", "empty", "not_a_code", "code_of_nothing", "upper_case", "cut_short",
                                  "padded", "other_operation", "other_target", "other_list"])
def test_a_confirmation_without_the_code_of_the_list_writes_nothing(client, db_session, listed, written, route,
                                                                   kind):
    """No code, something that is not a code, the code of another operation, of another target or of another
    list: 409 `matches_unconfirmed` with the list as it is, its code and `changed`; no statement but SELECTs is
    sent, and nothing is left of the attempt. The code that was answered then confirms."""
    s = listed
    shown = ask(client, s, route)
    token = wrong_codes(s, route, shown["confirm_token"])[kind]
    assert token != shown["confirm_token"]
    before = state(db_session)

    with written() as sent:
        answer = confirm_with(client, s, route, token)

    fresh = unconfirmed(answer)
    assert fresh == {**shown, "changed": True}
    assert sent == [] and state(db_session) == before
    assert confirm_with(client, s, route, fresh["confirm_token"]).status_code in (200, 201)


@pytest.mark.parametrize("route", ["merge", "release"])
def test_the_code_without_the_confirming_parameter_confirms_nothing(client, db_session, listed, written, route):
    s = listed
    shown = ask(client, s, route)
    before = state(db_session)
    body = {"json": {"entry_ids": [s["a"], s["other"]]}} if route == "merge" else {}
    path = "/splits/merge" if route == "merge" else f"/splits/{s['group']}/release"

    with written() as sent:
        answers = [client.post(path, params={"confirm_token": shown["confirm_token"], **more}, **body)
                   for more in ({}, {"release_matches": "false"})]

    assert [unconfirmed(answer) for answer in answers] == [shown, shown]  # asked, not confirmed: `changed` false
    assert sent == [] and state(db_session) == before


def swapped(s):
    """The 90's match moves to another line and the 40's takes its place: one match before, one after, another."""
    def change(other):
        first, third = s["lines"][0], s["lines"][2]
        other.execute(update(StatementCoverage).where(StatementCoverage.entry_id == s["other"]).values(line_id=third))
        other.execute(update(StatementCoverage).where(StatementCoverage.entry_id == s["spare"]).values(line_id=first))
    return change


def added(s):
    """The 40's match lands on the other record of the merge: two matches where one was previewed."""
    return lambda other: other.execute(
        update(StatementCoverage).where(StatementCoverage.entry_id == s["spare"]).values(entry_id=s["a"]))


def gone(s, line: int):
    """The previewed match is released by something else."""
    def change(other):
        coverage_service.release_line(other, other.get(AccountStatement, s["statement"]), s["lines"][line],
                                      reason="test")
    return change


@pytest.mark.parametrize("change, now", [
    (swapped, [(2, "other", False)]),
    (added, [(0, "other", False), (2, "a", False)]),
], ids=["swapped", "added"])
def test_a_merge_confirmed_after_the_list_changed_releases_nothing(client, db_session, pg_engine, listed, written,
                                                                  change, now):
    """Between the preview and the confirmation another request commits a change of the matches: an automatic
    match swapped for another one, or one more. The old code is refused, nothing is released (not even a match
    that is in both lists), and the answer carries the list as it is with its own code."""
    s = listed
    shown = ask(client, s, "merge")
    elsewhere(pg_engine, change(s))
    before = state(db_session)

    with written() as sent:
        answer = confirm_with(client, s, "merge", shown["confirm_token"])

    fresh = unconfirmed(answer)
    assert (fresh["changed"], fresh["count"]) == (True, len(now))
    assert fresh["confirm_token"] == expected_code(s, "merge", *now) != shown["confirm_token"]
    assert sorted((match["line_id"], row["entry_id"]) for match in fresh["matches"] for row in match["rows"]) == \
        sorted((s["lines"][line], s[entry]) for line, entry, _ in now)
    assert sent == [] and state(db_session) == before
    assert groups(db_session) == [(s["group"],) + groups(db_session)[0][1:]]  # no new group

    again = confirm_with(client, s, "merge", fresh["confirm_token"])

    assert again.status_code == 201, again.text
    assert len(again.json()["released_matches"]) == len(now)


@pytest.mark.parametrize("route, line", [("merge", 0), ("release", 1)])
def test_a_confirmation_after_the_matches_went_is_told_so_and_writes_nothing(client, db_session, pg_engine, listed,
                                                                            written, route, line):
    """The previewed match is gone when the confirmation arrives: the empty list is not the list that was
    confirmed. 409 `matches_unconfirmed` with no match, `changed` and the code of the empty list; nothing is
    written. Going on with that code, or with the plain call, does the merge / release with nothing released."""
    s = listed
    shown = ask(client, s, route)
    elsewhere(pg_engine, gone(s, line))
    before = state(db_session)

    with written() as sent:
        answer = confirm_with(client, s, route, shown["confirm_token"])

    fresh = unconfirmed(answer)
    assert (fresh["count"], fresh["matches"], fresh["changed"]) == (0, [], True)
    assert fresh["confirm_token"] == expected_code(s, route) != shown["confirm_token"]
    assert sent == [] and state(db_session) == before

    again = confirm_with(client, s, route, fresh["confirm_token"])

    assert again.status_code in (200, 201), again.text
    assert again.json()["released_matches"] == []


@pytest.mark.parametrize("route", ["merge", "release"])
def test_a_confirmation_with_nothing_in_the_way_still_needs_the_code(client, seed, db_session, written, route):
    """Nothing is matched at all. The plain call would go through; a call that says it confirms a list has to
    name it: without a code it is answered the empty list and its code, and writes nothing."""
    card = _card(seed, db_session)
    a, b = seed.entry(card, "-300", day=DAY), seed.entry(card, "-120", day=DAY)
    db_session.commit()
    s = {"a": a.id, "other": b.id}
    if route == "release":
        s["group"] = merge(client, s["a"], s["other"]).json()["group_id"]
    before = state(db_session)

    with written() as sent:
        answer = confirm_with(client, s, route, None)

    fresh = unconfirmed(answer)
    assert (fresh["count"], fresh["changed"]) == (0, True)
    assert fresh["confirm_token"] == (code("merge", sorted([s["a"], s["other"]])) if route == "merge"
                                      else code("release", s["group"]))
    assert sent == [] and state(db_session) == before
    assert confirm_with(client, s, route, fresh["confirm_token"]).status_code in (200, 201)


def test_the_release_previews_code_is_the_releases_and_does_not_move(client, seed, db_session, run):
    """`GET …/release-preview` and the release's own 409 carry one code for one state; asked again, the same
    code; and the preview's code confirms the release. It covers `would_fill`, which the dialog shows."""
    s = matched_group(client, seed, db_session, run, "whole")

    shown = [preview(client, s["group"]).json()["matches"] for _ in range(3)]
    asked = [unconfirmed(release(client, s["group"])) for _ in range(2)]

    tokens = {item["confirm_token"] for item in shown + asked}
    assert tokens == {code("release", s["group"],
                           [(s["statement"], s["line"], s["a"], s["group"]),
                            (s["statement"], s["line"], s["b"], s["group"])],
                           [(s["a"], ["name"]), (s["b"], ["merchant"])])}
    assert all(item == shown[0] for item in shown + asked)
    (token,) = tokens
    assert client.post(f"/splits/{s['group']}/release", params=confirming(token)).status_code == 200


def test_a_release_confirmed_after_what_it_would_fill_changed_asks_again(client, seed, db_session, run, pg_engine,
                                                                        written):
    """The matches are the same, but a member the dialog said would take the group's name got a name of its own
    meanwhile: the code no longer fits, nothing is written, and the new preview lists what would be filled now."""
    s = matched_group(client, seed, db_session, run, "whole")
    shown = preview(client, s["group"]).json()["matches"]
    elsewhere(pg_engine, lambda other: other.execute(
        update(LedgerEntry).where(LedgerEntry.id == s["a"]).values(name="測試補名")))
    before = state(db_session)

    with written() as sent:
        answer = client.post(f"/splits/{s['group']}/release", params=confirming(shown["confirm_token"]))

    fresh = unconfirmed(answer)
    assert (fresh["changed"], fresh["matches"]) == (True, shown["matches"])
    assert fresh["would_fill"] == [{"entry_id": s["b"], "fields": ["merchant"]}] != shown["would_fill"]
    assert fresh["confirm_token"] != shown["confirm_token"]
    assert sent == [] and state(db_session) == before
    released = client.post(f"/splits/{s['group']}/release", params=confirming(fresh["confirm_token"]))
    assert released.status_code == 200 and released.json()["filled"] == fresh["would_fill"]


# --- what a release does to a statement the owner confirmed ------------------------------------------------------

@pytest.fixture
def confirm(client, monkeypatch):
    """The owner's 確認 of a statement, through its route (behind the reconciliation flag)."""
    monkeypatch.setenv(auth.FEATURE_ENV, "true")

    def confirmed(card_id, statement_id):
        response = client.post(f"/accounts/{card_id}/statements/{statement_id}/confirm", json={})
        assert response.status_code == 200, response.text

    return confirmed


def statement_row(db, statement_id) -> dict:
    db.expire_all()
    row = db.get(AccountStatement, statement_id)
    return {"status": row.status, "needs_recheck": row.needs_recheck, "matched": row.matched_count,
            "open_cases": row.open_case_count, "total": row.statement_total, "due": row.due_date,
            "conflict": row.conflict_open}


def bill_inputs(db, card_id) -> dict:
    """What the bill, 已繳 and 剩餘 are computed from: the account's period summary (charges, the statement's
    printed total, the balance)."""
    db.expire_all()
    return ledger_service.period_summary(db, card_id, *SEP)


def gap(db, statement_id, card_id) -> Decimal:
    db.expire_all()
    return rec.balance_gap(db, db.get(AccountStatement, statement_id), [card_id])


@pytest.fixture
def confirmed_apart(client, seed, db_session, run, confirm):
    """A 300 and a 120 merged; the statement prints each alone and the run matches each; the owner confirmed it."""
    card = _card(seed, db_session)
    a, b = seed.entry(card, "-300", day=DAY), seed.entry(card, "-120", day=DAY)
    db_session.commit()
    a_id, b_id, card_id = a.id, b.id, card.id
    group_id = merge(client, a_id, b_id).json()["group_id"]
    db_session.expire_all()
    stmt, _, _ = _submit(db_session, run, card, [_line(1, DAY, "測試小館", 300), _line(2, DAY, "測試飲料店", 120)])
    statement_id = stmt.id
    assert _cases(db_session, statement_id, "open") == []
    confirm(card_id, statement_id)
    return {"group": group_id, "a": a_id, "b": b_id, "card": card_id, "statement": statement_id}


def test_the_preview_marks_a_confirmed_statement(client, db_session, confirmed_apart):
    s = confirmed_apart

    shown = preview(client, s["group"]).json()["matches"]

    assert [(m["statement_id"], m["statement_status"], m["outside_period"]) for m in shown["matches"]] == \
        [(s["statement"], "reconciled", False)] * 2
    assert (shown["count"], shown["confirmed_statements"], shown["outside_period"]) == (2, 1, 0)


def test_a_release_on_a_confirmed_statement_changes_no_status_and_no_bill_figure(client, db_session,
                                                                               confirmed_apart):
    """The statement stays confirmed. The release flags it and lowers its matched count; its total, its due date,
    its cases, the balance gap and every figure a bill is computed from stay as they are. The next run matches the
    two lines to the two records again and clears the flag."""
    s = confirmed_apart
    row, bill, held = statement_row(db_session, s["statement"]), bill_inputs(db_session, s["card"]), \
        gap(db_session, s["statement"], s["card"])
    assert (row["status"], row["needs_recheck"], row["matched"], row["open_cases"]) == ("reconciled", False, 2, 0)

    assert release(client, s["group"], confirmed=True).status_code == 200

    assert statement_row(db_session, s["statement"]) == {**row, "needs_recheck": True, "matched": 0}
    assert bill_inputs(db_session, s["card"]) == bill
    assert gap(db_session, s["statement"], s["card"]) == held  # both records are inside the period
    assert _cases(db_session, s["statement"], "open") == []

    rescan(db_session, s["statement"])

    assert statement_row(db_session, s["statement"]) == row
    assert bill_inputs(db_session, s["card"]) == bill and gap(db_session, s["statement"], s["card"]) == held


def test_a_confirmed_statement_stays_confirmed_with_the_case_the_next_run_opens(client, db_session, printed_whole,
                                                                               confirm):
    """The statement printed the group as one line. After the release no record equals that line: the next run
    opens it as unmatched. The statement is still `reconciled`, now with open cases, and its total and the bill
    figures are unchanged; nothing sets the status back by itself in either direction."""
    s = printed_whole
    confirm(s["card"], s["statement"])
    row, bill = statement_row(db_session, s["statement"]), bill_inputs(db_session, s["card"])
    assert (row["status"], row["matched"], row["open_cases"]) == ("reconciled", 1, 0)
    shown = preview(client, s["group"]).json()["matches"]
    assert (shown["confirmed_statements"], shown["back_to_inbox"]) == (1, 1)

    assert release(client, s["group"], confirmed=True).status_code == 200
    assert statement_row(db_session, s["statement"]) == {**row, "needs_recheck": True, "matched": 0}

    rescan(db_session, s["statement"])

    after = statement_row(db_session, s["statement"])
    assert (after["status"], after["needs_recheck"], after["matched"]) == ("reconciled", False, 0)
    assert after["open_cases"] > 0 and (after["total"], after["due"]) == (row["total"], row["due"])
    assert bill_inputs(db_session, s["card"]) == bill


def test_a_match_outside_the_period_is_marked_and_moves_the_balance_gap_until_it_is_matched_again(
        client, seed, db_session, run):
    """The balance gap is the one statement figure that reads matches: a record posted after the period end counts
    for the statement that matched it. The preview marks such a match; released, the gap differs by that record
    until the next run matches the line again."""
    card = _card(seed, db_session)
    inside = seed.entry(card, "-120", day=date(2026, 9, 28))
    late = seed.entry(card, "-300", day=date(2026, 10, 1))
    db_session.commit()
    inside_id, late_id, card_id = inside.id, late.id, card.id
    group_id = merge(client, inside_id, late_id).json()["group_id"]
    db_session.expire_all()
    stmt, (first, second), _ = _submit(db_session, run, card, [_line(1, date(2026, 9, 28), "測試飲料店", 120),
                                                               _line(2, date(2026, 9, 30), "測試小館", 300)])
    statement_id, second_id = stmt.id, second.id
    assert {c.entry_id for c in _active(db_session, statement_id)} == {inside_id, late_id}
    held = gap(db_session, statement_id, card_id)

    shown = preview(client, group_id).json()["matches"]

    assert {m["line_id"]: m["outside_period"] for m in shown["matches"]} == {first.id: False, second_id: True}
    assert shown["outside_period"] == 1

    assert release(client, group_id, confirmed=True).status_code == 200
    assert gap(db_session, statement_id, card_id) == held - Decimal("300")

    rescan(db_session, statement_id)

    assert {c.entry_id for c in _active(db_session, statement_id)} == {inside_id, late_id}
    assert gap(db_session, statement_id, card_id) == held


# --- a merge that makes a matched line read as the new group -----------------------------------------------------

def merging(seed, db, run, amounts, printed) -> dict:
    """Records of one day on a live card, and a statement that prints a line for each amount in `printed`: the run
    matches each of those lines to its record."""
    card = _card(seed, db)
    ids = [seed.entry(card, str(amount), day=DAY).id for amount in amounts]
    db.commit()
    card_id = card.id
    stmt, lines, _ = _submit(db, run, card, [_line(n + 1, DAY, "測試商店", -amount) for n, amount in enumerate(printed)])
    matched = {c.line_id: c.entry_id for c in _active(db, stmt.id)}
    assert sorted(matched.values()) == sorted(ids[:len(printed)]) and len(matched) == len(printed)
    return {"card": card_id, "ids": ids, "statement": stmt.id, "matched": matched}


@pytest.mark.parametrize("amounts, printed, flagged", [
    ((-990, -40), (-990,), 1),  # 1030 is within 5 % of the 990 line: the line reads as the group, not as the record
    ((-990, -52), (-990,), 1),  # the edge: 1042, the line is 52 away and the tolerance is 5 % of 1042 = 52.1
    ((-990, -53), (-990,), 0),  # 1043: 53 away, tolerance 52.15
    ((-990, -150), (-990,), 0),  # 1140 is far from 990: the record is matched alone again
    ((-100, -10), (-100,), 1),  # small amounts: the tolerance is 10 at least
    ((-100, -11), (-100,), 0),
    ((-990, -40), (-990, -40), 2),  # the 990 line makes the group whole, so the 40 line loses its record too
    ((-300, -280), (-300, -280), 0),  # neither line is near 580
], ids=["990+40", "990+52", "990+53", "990+150", "100+10", "100+11", "both_matched", "two_alike"])
def test_the_merge_preview_says_which_lines_will_not_take_their_record_back(client, seed, db_session, run, amounts,
                                                                            printed, flagged):
    """`reads_as_group` is what the next run then does: a flagged line is left without a match, an unflagged one is
    matched to the same record again (now a member of the group, matched alone)."""
    s = merging(seed, db_session, run, amounts, printed)

    shown = unconfirmed(merge(client, *s["ids"]))

    assert shown["reads_as_group"] == flagged
    marks = {match["line_id"]: match["reads_as_group"] for match in shown["matches"]}
    assert merge(client, *s["ids"], confirmed=True).status_code == 201
    rescan(db_session, s["statement"])
    after = {c.line_id: c.entry_id for c in _active(db_session, s["statement"])}
    assert after == {line_id: entry_id for line_id, entry_id in s["matched"].items() if not marks[line_id]}


def test_a_line_that_is_exactly_the_merged_total_is_not_flagged(client, seed, db_session, run):
    """500, 20 and a 20 refund: the total is the 500 line itself, which the group can take as a whole."""
    card = _card(seed, db_session)
    ids = [seed.entry(card, "-500", day=DAY).id, seed.entry(card, "-20", day=DAY).id,
           seed.entry(card, "20", day=DAY).id]
    db_session.commit()
    stmt, _, _ = _submit(db_session, run, card, [_line(1, DAY, "測試商店", 500)])
    statement_id = stmt.id
    assert [c.entry_id for c in _active(db_session, statement_id)] == [ids[0]]

    shown = unconfirmed(merge(client, *ids))

    assert (shown["reads_as_group"], shown["matches"][0]["reads_as_group"]) == (0, False)
    group_id = merge(client, *ids, confirmed=True).json()["group_id"]
    rescan(db_session, statement_id)
    assert [(c.entry_id, c.group_id) for c in _active(db_session, statement_id)] == [(i, group_id) for i in ids]


def test_what_the_owner_finds_after_such_a_merge(client, seed, db_session, run):
    """The line is back as a plain unmatched line and both records as in the ledger only. Nothing books a second
    entry by itself: the guard of the automatic bookings still takes the record for the owner's. The owner's own
    match of the line to the record goes through."""
    s = merging(seed, db_session, run, (-990, -40), (-990,))
    (line_id,) = s["matched"]
    assert merge(client, *s["ids"], confirmed=True).status_code == 201
    rescan(db_session, s["statement"])

    opened = {(case.kind, case.line_id, case.entry_id): case for case in _cases(db_session, s["statement"], "open")
              if case.kind != "balance_gap"}
    assert set(opened) == {("line_unmatched", line_id, None), ("entry_unmatched", None, s["ids"][0]),
                           ("entry_unmatched", None, s["ids"][1])}
    case = opened[("line_unmatched", line_id, None)]
    assert case.context == {} and reconciliation_actions.allowed(case) == ["match", "create_entry", "backfill_entry",
                                                                           "dismiss"]
    statement = db_session.get(AccountStatement, s["statement"])
    rules = rec.rules_for(settings_service.reconciliation_rules(db_session), statement.period_end)
    twins = stand_ins.owner_twins(db_session, statement, db_session.get(StatementLine, line_id), [s["card"]], rules,
                                  settlement_parts=True)
    assert s["ids"][0] in twins

    engine.apply_action(db_session, case_id=case.id, action="match",
                        params={"line_id": line_id, "entry_id": s["ids"][0]}, actor="owner", label="owner-test")
    db_session.commit()
    assert [(c.entry_id, c.match_kind) for c in _active(db_session, s["statement"])] == [(s["ids"][0], "manual")]


def test_a_release_preview_never_carries_the_flag(client, seed, db_session, run):
    s = matched_group(client, seed, db_session, run, "member")

    shown = preview(client, s["group"]).json()["matches"]

    assert (shown["reads_as_group"], [match["reads_as_group"] for match in shown["matches"]]) == (0, [False])


# --- what a row of a match is ------------------------------------------------------------------------------------

def _children_of(match: dict) -> list[str | None]:
    return [row["child"] for row in match["rows"]]


@pytest.mark.parametrize("children, total, expected", [
    ((), 580, [None, None]),
    ((("fee", "-9"),), 589, [None, None, "fee"]),
    ((("discount", "5"),), 575, [None, None, "discount"]),
    ((("fee", "-9"), ("discount", "5")), 584, [None, None, "fee", "discount"]),
], ids=["no child", "a fee", "a discount", "a fee and a discount"])
def test_the_rows_of_a_match_say_which_are_fee_or_discount_children(client, seed, db_session, run, written, children,
                                                                     total, expected):
    """A group of two records printed as one line that also covers the first member's children: the members' rows
    carry `child` null and each child's row its kind. The count of matches and the code do not depend on it."""
    card = _card(seed, db_session)
    members = [seed.entry(card, "-300", day=DAY).id, seed.entry(card, "-280", day=DAY).id]
    kids = [seed.entry(card, amount, kind=kind, day=DAY, parent_entry_id=members[0]).id for kind, amount in children]
    db_session.commit()
    group_id = merge(client, *members).json()["group_id"]
    db_session.expire_all()
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, DAY, "測試餐廳", total)])
    statement_id, line_id = stmt.id, line.id
    covered = sorted(c.entry_id for c in _active(db_session, statement_id))
    assert covered == sorted(members + kids)
    before = state(db_session)

    with written() as sent:
        shown = preview(client, group_id).json()["matches"]
        asked = unconfirmed(release(client, group_id))

    (match,) = shown["matches"]
    assert sorted(_children_of(match), key=str) == sorted(expected, key=str)
    assert {row["entry_id"]: row["child"] for row in match["rows"]} == \
        {**dict.fromkeys(members), **{kid: kind for kid, (kind, _) in zip(kids, children)}}
    assert asked == shown and shown["count"] == 1
    assert shown["confirm_token"] == code("release", group_id, [
        (statement_id, line_id, row["entry_id"], row["group_id"] or 0) for row in match["rows"]])
    assert sent == [] and state(db_session) == before


def test_a_fee_record_of_its_own_is_not_a_child(client, seed, db_session, run):
    """A record whose kind is fee but that has no parent is a record: `child` is about the parent link."""
    card = _card(seed, db_session)
    a = seed.entry(card, "-300", day=DAY).id
    own = seed.entry(card, "-45", kind="fee", day=DAY).id
    lone = seed.entry(card, "-90", day=DAY).id
    db_session.commit()
    stmt, _, _ = _submit(db_session, run, card, [_line(1, DAY, "測試商店", 90)])
    (claim,) = _active(db_session, stmt.id)
    assert claim.entry_id == lone
    db_session.execute(update(StatementCoverage).where(StatementCoverage.id == claim.id).values(entry_id=own))
    db_session.commit()  # the same shape as a line that holds the fee record

    lines = entry_grouping._matched_lines(db_session, [a, own])
    shown = entry_grouping._preview(db_session, lines, ANY_CODE)

    assert [match["rows"] for match in shown["matches"]] == [[{"entry_id": own, "group_id": None, "child": None}]]


# --- accounts with a settlement source ----------------------------------------------------------------------------

SETTLE_DAY = date(2026, 9, 14)


def owner_recorded(client, seed, db, run, stub) -> dict:
    """An account with a settlement source whose owner recorded a 12305 settlement as two records, 7000 and 5305,
    in one group. The statement prints the one line, the feed offers the settlement, and the run matches the line
    to the owner's group as a whole."""
    bank, _ = settlement_bank(seed, db)
    rows = [seed.entry(bank, amount, day=SETTLE_DAY) for amount in ("-7000", "-5305")]
    db.commit()
    ids, bank_id = [row.id for row in rows], bank.id
    group_id = merge(client, *ids).json()["group_id"]
    db.expire_all()
    stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)))
    statement_id = submit_bank(db, run, bank, [settle_line(1, SETTLE_DAY, "-12305")])
    assert [(c.entry_id, c.group_id, c.match_kind) for c in _active(db, statement_id)] == \
        [(entry_id, group_id, "auto") for entry_id in ids]
    line_id = _active(db, statement_id)[0].line_id
    return {"bank": bank_id, "group": group_id, "ids": ids, "statement": statement_id, "line": line_id}


def test_a_match_on_a_settlement_line_is_not_released(client, seed, db_session, run, portfolio_stub, written):
    """Refused by the release with and without the confirmation, and by the preview, with the rows and the reason;
    nothing is written."""
    s = owner_recorded(client, seed, db_session, run, portfolio_stub)
    before = state(db_session)

    with written() as sent:
        answers = [release(client, s["group"]), release(client, s["group"], confirmed=True),
                   preview(client, s["group"])]

    for response in answers:
        detail = json.loads(refused(response, "settlement_matched"))
        assert detail["matches"] == [
            {"entry_id": entry_id, "group_id": s["group"], "account_id": s["bank"], "statement_id": s["statement"],
             "line_id": s["line"], "reason": "settlement_line"} for entry_id in s["ids"]]
        assert "portfolio feed" in detail["how"]
    assert sent == [] and state(db_session) == before


@pytest.mark.parametrize("reason", ["settlement_line", "dividend_line"])
def test_a_merge_does_not_release_a_match_on_a_feed_line(client, seed, db_session, run, portfolio_stub, written,
                                                         reason):
    """The owner recorded the settlement (or the dividend) as one entry and the run matched the line to it. Merging
    that entry with another one would release the match: refused, confirmed or not."""
    bank, _ = settlement_bank(seed, db_session)
    if reason == "settlement_line":
        amount, line = "-12305", settle_line(1, SETTLE_DAY, "-12305")
        portfolio_stub.rows = feed(("2026-09-10", "2026-09-14", "-12305", ("ct:5",)))
    else:
        amount, line = "990", dividend_line(1, SETTLE_DAY, "990")
        portfolio_stub.dividends = [dividend_row(7, "2026-09-13", "990")]
    kind = "expense" if reason == "settlement_line" else "income"
    recorded = seed.entry(bank, amount, kind=kind, day=SETTLE_DAY)
    other = seed.entry(bank, "-40" if kind == "expense" else "40", kind=kind, day=SETTLE_DAY)
    db_session.commit()
    recorded_id, other_id = recorded.id, other.id
    statement_id = submit_bank(db_session, run, bank, [line])
    assert [c.entry_id for c in _active(db_session, statement_id)] == [recorded_id]
    before = state(db_session)

    with written() as sent:
        answers = [merge(client, recorded_id, other_id), merge(client, recorded_id, other_id, confirmed=True)]

    for response in answers:
        (match,) = json.loads(refused(response, "settlement_matched"))["matches"]
        assert (match["entry_id"], match["reason"]) == (recorded_id, reason)
    assert sent == [] and state(db_session) == before


def test_an_ordinary_line_of_a_settlement_account_is_released_as_on_any_account(client, seed, db_session, run,
                                                                              portfolio_stub):
    """Only settlement and dividend lines are held back: a purchase the same account's statement prints is
    previewed, released with the confirmation and matched again by the next run."""
    bank, _ = settlement_bank(seed, db_session)
    a, b = seed.entry(bank, "-300", day=SETTLE_DAY), seed.entry(bank, "-120", day=SETTLE_DAY)
    db_session.commit()
    a_id, b_id = a.id, b.id
    group_id = merge(client, a_id, b_id).json()["group_id"]
    db_session.expire_all()
    statement_id = submit_bank(db_session, run, bank, [bank_line(1, SETTLE_DAY, "測試超市", "-300"),
                                                       settle_line(2, SETTLE_DAY, "-12305")])
    assert [c.entry_id for c in _active(db_session, statement_id)] == [a_id]

    shown = preview(client, group_id).json()
    assert shown["matches"]["count"] == 1
    assert release(client, group_id, confirmed=True).status_code == 200
    rescan(db_session, statement_id)

    assert [c.entry_id for c in _active(db_session, statement_id)] == [a_id]
    assert db_session.scalar(select(func.count(SettlementBooking.id))) == 0


def test_why_a_feed_line_match_is_held_back(client, seed, db_session, run, portfolio_stub, policy_on, monkeypatch):
    """What the refusal prevents, shown with the check switched off: the owner's two records are apart, none of them
    equals the settlement line, so the next run takes the line for a settlement nobody recorded and the policy
    books the transfer from the feed, beside the owner's records. With the group in place nothing is booked."""
    policy_on()
    s = owner_recorded(client, seed, db_session, run, portfolio_stub)
    policy_service.run_policy(db_session, s["statement"])
    db_session.commit()
    assert db_session.scalar(select(func.count(SettlementBooking.id))) == 0  # the group is the owner's record

    monkeypatch.setattr(entry_grouping, "_feed_lines", lambda db, lines: {})
    assert release(client, s["group"], confirmed=True).status_code == 200
    rescan(db_session, s["statement"])
    policy_service.run_policy(db_session, s["statement"])
    db_session.commit()

    assert db_session.scalar(select(SettlementBooking.status)) == "booked"
    on_bank = db_session.scalars(select(LedgerEntry.amount).where(LedgerEntry.account_id == s["bank"])
                                 .order_by(LedgerEntry.id)).all()
    assert on_bank == [Decimal("-7000"), Decimal("-5305"), Decimal("-12305")]  # the same settlement, twice


@pytest.fixture
def beside_a_dividend(client, seed, db_session, run, portfolio_stub):
    """A settlement account. The August statement printed a 990 deposit on its last day and the run matched it to
    the owner's 990 income. Two days later the September statement prints a 990 dividend; the owner's income is
    another statement's by then, so the line is a dividend nobody recorded and it is booked from the feed."""
    bank, _ = settlement_bank(seed, db_session, target=False)
    own = seed.entry(bank, "990", kind="income", day=date(2026, 8, 31))
    other = seed.entry(bank, "40", kind="income", day=date(2026, 8, 31))
    db_session.commit()
    own_id, other_id, bank_id = own.id, other.id, bank.id
    august = submit_bank(db_session, run, bank, [bank_line(1, date(2026, 8, 31), "測試退款", "990")], period=AUG)
    assert [c.entry_id for c in _active(db_session, august)] == [own_id]
    portfolio_stub.dividends = [dividend_row(7, "2026-09-01", "990")]
    september = submit_bank(db_session, run, bank, [dividend_line(1, date(2026, 9, 2), "990")], opening="990")
    (case,) = [c for c in _cases(db_session, september, "open") if c.kind == "dividend"]
    _apply(db_session, case.id, "book_dividend", {"fingerprint": "dividend:7"})
    booked_id = db_session.scalar(select(SettlementBooking.in_entry_id))
    assert [c.entry_id for c in _active(db_session, september)] == [booked_id]
    return {"bank": bank_id, "own": own_id, "other": other_id, "statement": august, "september": september,
            "booked": booked_id}


def test_a_match_that_keeps_a_record_from_being_a_dividend_twin_is_not_released(client, db_session,
                                                                              beside_a_dividend, written):
    """The owner's 990 is matched to its own line. Unmatched, it would be taken for the owner's record of the
    booked dividend (same amount, two days apart) and that booking would be deleted: the merge is refused."""
    s = beside_a_dividend
    before = state(db_session)

    with written() as sent:
        answers = [merge(client, s["own"], s["other"]), merge(client, s["own"], s["other"], confirmed=True)]

    for response in answers:
        (match,) = json.loads(refused(response, "settlement_matched"))["matches"]
        assert (match["entry_id"], match["statement_id"], match["reason"]) == (s["own"], s["statement"],
                                                                               "dividend_twin")
    assert sent == [] and state(db_session) == before


def test_why_a_dividend_twin_match_is_held_back(client, db_session, beside_a_dividend, monkeypatch):
    """With the check switched off: the merge releases the owner's match, and the August line does not take the
    record back (grouped with a 40, the group as a whole is too close to the line for the run to pick the member
    alone). The next run of the statement that printed the dividend then deletes the entry the system booked for
    it, because the owner's unmatched 990 now reads as the owner's own record of that dividend."""
    s = beside_a_dividend
    monkeypatch.setattr(entry_grouping, "_dividend_twins", lambda db, lines: set())

    assert merge(client, s["own"], s["other"], confirmed=True).status_code == 201
    rescan(db_session, s["statement"])
    assert _active(db_session, s["statement"]) == []
    assert db_session.get(LedgerEntry, s["booked"]) is not None  # August prints no dividend: nothing retired yet
    rec.reconcile(db_session, s["september"])
    db_session.commit()

    db_session.expire_all()
    assert db_session.get(LedgerEntry, s["booked"]) is None
    assert db_session.execute(select(SettlementBooking.status, SettlementBooking.reason)).one() == ("retired", "twin")
