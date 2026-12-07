"""Inbox read model and batch apply (spec 2026-10-21 §4–§5). Synthetic data only."""
import uuid
from datetime import date
from decimal import Decimal

import pytest

from app import auth
from app.models import LedgerEntry, ReconciliationCase
from tests.integration.statement_fixtures import (  # noqa: F401
    _card, _cases, _line, _submit, run,
)
# top-level import is safe: test_reconciliation_actions_transfer does not import this module
from tests.integration.test_reconciliation_actions_transfer import (  # noqa: E402,F401
    _adjust, _ambiguous_case, _delta, _fresh, _needs_peer, _pair_params, orphan_pair, pair,
)

TOKENS = "spa:spa-token,hermes:hermes-token"
SCOPES = "spa=legacy; hermes=read,propose,enqueue"
S = {"Authorization": "Bearer spa-token"}
H = {"Authorization": "Bearer hermes-token"}
DAY = date(2026, 9, 3)
GDAY = date(2026, 9, 5)


@pytest.fixture(autouse=True)
def recon_env(monkeypatch):
    monkeypatch.setenv(auth.TOKENS_ENV, TOKENS)
    monkeypatch.setenv(auth.SCOPES_ENV, SCOPES)
    monkeypatch.setenv(auth.FEATURE_ENV, "true")


def _bank(seed, db, name="樂天", **extra):
    account = seed.account(name, statement_live_from=date(2026, 9, 1), **extra)
    db.commit()
    return account


def _inbox(client, **params):
    res = client.get("/reconciliation/inbox", headers=S, params=params)
    assert res.status_code == 200, res.text
    return res.json()


def _items(body, question=None):
    items = [item for account in body["accounts"] for item in account["items"]]
    return items if question is None else [i for i in items if i["question"] == question]


def _open_lines(db, statement_id):
    """The open line_unmatched / amount_delta cases of a statement (a bank statement may also open a balance_gap)."""
    return [c for c in _cases(db, statement_id, "open") if c.kind in ("line_unmatched", "amount_delta")]


def test_bank_only_card_with_buttons_and_rule_hint(client, seed, db_session, run):
    account = _bank(seed, db_session)
    stmt, (line,), _ = _submit(db_session, run, account, [_line(1, DAY, "放款還款 0903", -3865, "withdrawal")], kind="bank")
    body = _inbox(client)
    (item,) = _items(body, "bank_only")
    assert body["accounts"][0]["name"] == "樂天" and body["accounts"][0]["is_credit"] is False
    assert item["question"] == "bank_only" and item["folded"] is False
    assert item["actions"] == ["record", "match_candidate", "dismiss"]
    assert item["line"] == {"id": line.id, "date": "2026-09-03", "merchant": line.merchant_norm,
                            "amount": "-3865.0000", "line_kind": "withdrawal"}
    assert item["rule_hint"] == {"merchant_pattern": "放款還款", "line_kind": "withdrawal", "flow_sign": "-",
                                 "amount": "-3865.0000", "default_category_id": None}
    assert item["group_key"] == f"{account.id}|withdrawal|放款還款|-3865.0000"
    assert item["statement"] == {"id": stmt.id, "period_end": "2026-09-30"}
    assert body["counts"]["ask"] == 1 and body["counts"]["ask_items"] == 1


def test_two_same_lines_count_one_card(client, seed, db_session, run):
    account = _bank(seed, db_session)
    _submit(db_session, run, account, [_line(1, DAY, "放款還款 0903", -3865, "withdrawal"),
                                       _line(2, date(2026, 9, 25), "放款還款 0925", -3865, "withdrawal")], kind="bank")
    body = _inbox(client)
    assert (body["counts"]["ask"], body["counts"]["ask_items"]) == (1, 2)
    keys = {item["group_key"] for item in _items(body, "bank_only")}
    assert len(keys) == 1


def _two_transfers(seed, db, run, *, receipt: bool):
    """A live bank statement printing two 300 deposits; with `receipt`, beside one unclaimed owner settlement receipt
    of 600 (a repayment the owner recorded as one entry): (account, receipt entry or None)."""
    account = _bank(seed, db)
    entry = None
    if receipt:
        debt = seed.entry(account, "-600", kind="receivable", day=date(2026, 8, 14))
        db.flush()
        entry = seed.entry(account, "600", kind="receivable", day=DAY, is_settlement=True, settles_entry_id=debt.id,
                           name="收款 代付晚餐")
        db.commit()
    _submit(db, run, account, [_line(1, DAY, "跨行轉入 0903", 300, "deposit"),
                               _line(2, date(2026, 9, 4), "跨行轉入 0904", 300, "deposit")], kind="bank")
    return account, entry


def test_bank_line_names_the_settlement_entry_it_may_be_part_of(client, seed, db_session, run):
    """#392: each transfer of a repayment the owner recorded as one larger receipt is its own card, names the
    receipt and offers no rule; the buttons stay."""
    account, receipt = _two_transfers(seed, db_session, run, receipt=True)
    body = _inbox(client)
    items = _items(body, "bank_only")
    assert len(items) == 2
    for item in items:
        assert item["part_of"] == [{"id": receipt.id, "date": "2026-09-03", "title": "收款 代付晚餐", "amount": "600.0000",
                                    "account_id": account.id}]
        assert item["group_key"] is None and item["rule_hint"] is None
        assert "record" in item["actions"]
    (ledger_only,) = _items(body, "ledger_only")  # the receipt's own card: 你記了，銀行沒有
    assert ledger_only["entry"]["id"] == receipt.id and ledger_only["part_of"] == []
    assert (body["counts"]["ask"], body["counts"]["ask_items"]) == (3, 3)  # two line cards and the receipt's


def test_without_the_receipt_equal_lines_merge_as_before(client, seed, db_session, run):
    account, _ = _two_transfers(seed, db_session, run, receipt=False)
    body = _inbox(client)
    items = _items(body, "bank_only")
    assert [item["part_of"] for item in items] == [[], []]
    assert {item["group_key"] for item in items} == {f"{account.id}|deposit|跨行轉入|300.0000"}
    assert all(item["rule_hint"] is not None for item in items)
    assert (body["counts"]["ask"], body["counts"]["ask_items"]) == (1, 2)


def test_a_card_bank_only_item_has_no_part_of(client, seed, db_session, run):
    """No settlement class is eligible for a card line, so a larger unclaimed settlement entry on the card holds none."""
    card = _card(seed, db_session)
    debt = seed.entry(card, "9000", kind="payable", day=date(2026, 8, 14))
    db_session.flush()
    seed.entry(card, "-9000", kind="payable", day=DAY, is_settlement=True, settles_entry_id=debt.id)
    db_session.commit()
    _submit(db_session, run, card, [_line(1, DAY, "全聯", 580)])
    (item,) = _items(_inbox(client), "bank_only")
    assert item["part_of"] == [] and item["group_key"] is not None


def test_part_of_titles_a_nameless_receipt_outside_the_period_by_its_category(client, seed, db_session, run):
    """The receipt is dated before the statement period, so no listed case carries it: its title still falls back to
    the category name, never to the raw kind."""
    account = _bank(seed, db_session)
    lending = seed.category("代墊", kind="income")
    debt = seed.entry(account, "-600", kind="receivable", day=date(2026, 8, 10))
    db_session.flush()
    receipt = seed.entry(account, "600", kind="receivable", day=date(2026, 8, 28), is_settlement=True,
                         settles_entry_id=debt.id, category_id=lending.id)
    db_session.commit()
    _submit(db_session, run, account, [_line(1, DAY, "跨行轉入 0903", 300, "deposit")], kind="bank")
    body = _inbox(client)
    assert [i for i in _items(body) if (i["entry"] or {}).get("id") == receipt.id] == []  # no card of its own
    (item,) = _items(body, "bank_only")
    assert [(e["id"], e["title"]) for e in item["part_of"]] == [(receipt.id, "代墊")]


def test_a_proposed_record_on_a_held_line_still_names_the_settlement_entry(client, seed, db_session, run):
    """An assistant's pending proposal to record a held line would book the duplicate on 套用, so the proposed card
    names the entry too; a proposal that books nothing new (dismiss) names none."""
    account, receipt = _two_transfers(seed, db_session, run, receipt=True)
    income = seed.category("其他收入", kind="income")
    db_session.commit()
    first, second = sorted(_items(_inbox(client), "bank_only"), key=lambda i: i["line"]["id"])
    for item, action, params in ((first, "create_entry", {"kind": "income", "category_id": income.id}),
                                 (second, "dismiss", {"note": "不記"})):
        res = client.post(f"/reconciliation/cases/{item['case_id']}/proposals", headers=H,
                          json={"action": action, "params": params, "rationale": "r", "confidence": "0.9"})
        assert res.status_code == 201, res.text
    proposed = {i["proposal"]["action"]: i for i in _items(_inbox(client), "proposed")}
    assert [e["id"] for e in proposed["create_entry"]["part_of"]] == [receipt.id]
    assert proposed["dismiss"]["part_of"] == []
    assert proposed["create_entry"]["rule_hint"] is None and proposed["create_entry"]["group_key"] is None


def test_transfer_and_settlement_and_installment(client, seed, db_session, run):
    account = _bank(seed, db_session)
    _submit(db_session, run, account, [
        _line(1, DAY, "他行轉入", 500, "transfer_in"),
        _line(2, DAY, "交割股款 1234", -9000, "withdrawal"),
    ], kind="bank")
    card = _card(seed, db_session)
    _submit(db_session, run, card, [_line(1, DAY, "分期 1/3", 300, "installment", installment_seq=1, installment_total=3)])
    body = _inbox(client)
    by_q = {item["question"]: item for item in _items(body)}  # one item per question in this fixture
    assert by_q["transfer"]["actions"] == ["match_candidate", "dismiss"] and by_q["transfer"]["rule_hint"] is None
    assert by_q["settlement"]["actions"] == [] and by_q["settlement"]["folded"] is True
    assert by_q["other"]["folded"] is True and by_q["other"]["actions"] == ["dismiss"]
    assert body["counts"]["settlement"] == 1 and body["counts"]["other"] >= 1
    assert body["counts"]["dividend"] == 0


def test_historical_statement_cases_are_absent(client, seed, db_session, run):
    card = _card(seed, db_session, live=False)
    _submit(db_session, run, card, [_line(1, DAY, "神秘", 77)])
    assert _items(_inbox(client)) == []


def test_amount_differs_hides_accept_on_a_transfer_entry(client, seed, db_session, run):
    from tests.integration.statement_fixtures import _transfer
    account = _bank(seed, db_session)
    other = seed.account("錢包")
    _transfer(seed, account, other, "879", DAY)  # the bank shows 888: a near delta on a protected transfer leg
    db_session.commit()
    _submit(db_session, run, account, [_line(1, DAY, "卡費", -888, "withdrawal")], kind="bank")
    items = [i for i in _items(_inbox(client)) if i["question"] == "amount_differs"]
    assert items and "accept_bank_amount" not in items[0]["actions"]
    assert items[0]["transfer"]["adjust_transfer"] is not None


def test_inbox_counts_ignore_limit(client, seed, db_session, run):
    account = _bank(seed, db_session)
    _submit(db_session, run, account, [_line(n, DAY, f"店{n}", -10 * n, "withdrawal") for n in range(1, 5)], kind="bank")
    body = _inbox(client, limit=2)
    assert len(_items(body)) == 2 and body["counts"]["ask_items"] == 4


def test_inbox_adjustable_true_for_split_member_false_for_child(client, seed, db_session, run):
    """`adjustable` mirrors ledger_actions: a split member is adjustable like a standalone entry (2026-10-24 spec
    §5.3, re-stated from review Should 2's "a group member gets no button"); a member of another group kind, a child
    or a scheduled entry gets no button. Adapted fixture: the entry is standalone when the statement reconciles and
    changes shape afterwards; the dirty triggers are off in tests, so the case keeps naming it."""
    account = _bank(seed, db_session)
    entry = seed.entry(account, "-879", day=DAY, merchant="卡費")
    db_session.commit()
    _submit(db_session, run, account, [_line(1, DAY, "卡費", -888, "withdrawal")], kind="bank")

    def offered() -> bool:
        items = [i for i in _items(_inbox(client)) if i["question"] == "amount_differs"]
        assert items
        return "accept_bank_amount" in items[0]["actions"]

    assert offered()  # control: the standalone entry is adjustable
    entry.group_id = seed.group("split").id
    db_session.commit()
    assert offered()  # a split member
    entry.group_id = seed.group("reward_claim").id
    db_session.commit()
    assert not offered()
    entry.group_id = None
    entry.parent_entry_id = seed.entry(account, "-5000", day=DAY, merchant="母").id
    db_session.commit()
    assert not offered()  # a child
    entry.parent_entry_id = None
    seed.instance(seed.definition([seed.line("expense", account, "-879")]), 1, DAY, status="posted", entries=[entry])
    db_session.commit()
    assert not offered()


def test_default_category_comes_from_a_rule_or_a_past_entry(client, seed, db_session, run):
    from app.models import ReconciliationOwnerRule
    account = _bank(seed, db_session)
    food = seed.category("飲食")
    seed.entry(account, "-100", day=date(2026, 8, 1), merchant="放款還款", category_id=food.id)
    db_session.commit()
    _submit(db_session, run, account, [_line(1, DAY, "放款還款 0903", -3865, "withdrawal")], kind="bank")
    (item,) = _items(_inbox(client), "bank_only")
    assert item["rule_hint"]["default_category_id"] == food.id
    loan = seed.category("信貸")
    db_session.add(ReconciliationOwnerRule(account_id=account.id, line_kind="withdrawal", merchant_pattern="放款還款",
                                           flow_sign="-", amount=None, action="record", params={"category_id": loan.id},
                                           enabled=False))
    db_session.commit()
    (item,) = _items(_inbox(client), "bank_only")
    assert item["rule_hint"]["default_category_id"] == loan.id  # a rule (even disabled) beats a past entry


def test_search_candidates_excludes_claimed_and_listed_entries(client, seed, db_session, run):
    """Claimed = an active StatementCoverage row (written by hand, like test_reconciliation_actions_case does for
    coverage fixtures); listed = the case's own near candidate; a group member; all must be absent from the
    search."""
    from app.models import StatementCoverage
    account = _bank(seed, db_session)
    near = seed.entry(account, "-3000", day=date(2026, 9, 10), merchant="近")
    far = seed.entry(account, "-3000", day=date(2026, 10, 30), merchant="遠")
    plus = seed.entry(account, "3000", day=DAY, merchant="收入")
    claimed = seed.entry(account, "-3000", day=date(2026, 9, 5), merchant="已對")
    listed = seed.entry(account, "-3860", day=DAY, merchant="近似")  # delta 5 → the case's near candidate
    db_session.commit()
    stmt, (line,), _ = _submit(db_session, run, account, [_line(1, DAY, "店", -3865, "withdrawal")], kind="bank")
    (case,) = _open_lines(db_session, stmt.id)
    assert case.kind == "amount_delta" and [c["entry_id"] for c in case.candidates] == [listed.id]
    other, (other_line,), _ = _submit(db_session, run, _bank(seed, db_session, "別戶"),
                                      [_line(1, date(2026, 9, 5), "已對", -3000, "withdrawal")], kind="bank")
    # adapted: match_kind is one of auto/manual/agent (the brief's "exact" is a match_rule value)
    db_session.add(StatementCoverage(statement_id=other.id, line_id=other_line.id, event_id=other_line.event_id,
                                     entry_id=claimed.id, role="principal", match_rule="owner", match_kind="manual",
                                     status="active", snapshot={"flow": "-3000.0000"}))
    db_session.commit()
    # final review B4, re-stated 2026-10-24: a member of a non-split group (match refuses `entry_in_group`) is never
    # offered; split members are (test_inbox_search_lists_a_split_member_as_owner_override_…)
    member = seed.entry(account, "-3000", day=date(2026, 9, 6), merchant="分期")
    member.group_id = seed.group("installment").id
    db_session.commit()
    res = client.get(f"/reconciliation/inbox/cases/{case.id}/search", headers=S)
    assert res.status_code == 200, res.text
    ids = [c["entry_id"] for c in res.json()]
    assert near.id in ids
    assert far.id not in ids and plus.id not in ids and claimed.id not in ids and listed.id not in ids
    assert member.id not in ids
    assert all(c["reason"] == "search" for c in res.json())
    assert client.get("/reconciliation/inbox/cases/999999/search", headers=S).status_code == 404


def test_inbox_search_lists_a_split_member_as_owner_override_and_never_an_installment_member(client, seed, db_session,
                                                                                              run):
    """Spec §5.3 («AGENT-248 5»): search is an owner override — it lists a top-level split member (marked with its
    `group_id`) whether or not the matcher saw its group printed whole; an installment member and a split member's
    child are never listed."""
    account = _bank(seed, db_session)
    stmt, (line,), _ = _submit(db_session, run, account, [_line(1, DAY, "店", -3865, "withdrawal")], kind="bank")
    (case,) = _open_lines(db_session, stmt.id)
    standalone = seed.entry(account, "-3000", day=date(2026, 9, 4), merchant="單筆")
    split_group, installment_group = seed.group("split"), seed.group("installment")
    split_member = seed.entry(account, "-3000", day=date(2026, 9, 5), merchant="拆帳", group_id=split_group.id)
    seed.entry(account, "-865", day=date(2026, 9, 5), merchant="拆帳", group_id=split_group.id)
    child = seed.entry(account, "-10", day=date(2026, 9, 5), kind="fee", parent_entry_id=split_member.id)
    installment_member = seed.entry(account, "-3000", day=date(2026, 9, 6), merchant="分期",
                                    group_id=installment_group.id)
    db_session.commit()

    res = client.get(f"/reconciliation/inbox/cases/{case.id}/search", headers=S)

    assert res.status_code == 200, res.text
    by_id = {c["entry_id"]: c for c in res.json()}
    assert split_member.id in by_id and standalone.id in by_id
    assert installment_member.id not in by_id and child.id not in by_id
    assert by_id[split_member.id]["group_id"] == split_group.id and by_id[standalone.id]["group_id"] is None


def test_status_filter_and_scope(client, seed, db_session, run):
    assert client.get("/reconciliation/inbox", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/reconciliation/inbox", headers=S, params={"status": "weird"}).status_code == 422
    assert client.get("/reconciliation/inbox", headers=H).status_code == 200


# --- POST /reconciliation/inbox/apply (spec §5) ---------------------------------------------------------------------

def _apply(client, cases, action, params=None, answer="答", learn=None, headers=S):
    body = {"cases": [{"case_id": c.id, "case_version": c.version} for c in cases], "action": action,
            "params": params or {}, "answer": answer}
    if learn is not None:
        body["learn"] = learn
    return client.post("/reconciliation/inbox/apply", headers=headers, json=body)


def test_apply_record_books_and_audits_the_answer(client, seed, db_session, run):
    from app.models import LedgerEntry, ReconciliationAudit
    from sqlalchemy import select
    account = _bank(seed, db_session)
    food = seed.category("飲食")
    db_session.commit()
    stmt, (line,), _ = _submit(db_session, run, account, [_line(1, DAY, "放款還款", -3865, "withdrawal")], kind="bank")
    (case,) = _open_lines(db_session, stmt.id)
    res = _apply(client, [case], "record", {"category_id": food.id}, answer="記為支出 飲食")
    assert res.status_code == 200, res.text
    (result,) = res.json()["results"]
    assert result["status"] == "applied" and result["action_id"] and res.json()["rule_id"] is None
    booked = db_session.execute(select(LedgerEntry).where(LedgerEntry.account_id == account.id)).scalars().all()
    assert [(e.kind, e.amount, e.category_id) for e in booked] == [("expense", Decimal("-3865.0000"), food.id)]
    note = db_session.execute(select(ReconciliationAudit).where(ReconciliationAudit.event == "inbox_answer")).scalar_one()
    assert note.case_id == case.id and note.action_id == result["action_id"] and note.actor == "spa"
    assert note.detail == {"answer": "記為支出 飲食", "button": "record"}


def test_apply_refuses_a_stale_version_and_keeps_the_others(client, seed, db_session, run):
    account = _bank(seed, db_session)
    stmt, lines, _ = _submit(db_session, run, account, [_line(1, DAY, "甲", -10, "withdrawal"),
                                                        _line(2, DAY, "乙", -20, "withdrawal")], kind="bank")
    a, b = sorted(_open_lines(db_session, stmt.id), key=lambda c: c.line_id)
    stale = type("Ref", (), {"id": a.id, "version": a.version + 1})
    res = _apply(client, [stale, b], "dismiss", answer="忽略")
    assert res.status_code == 200
    results = {r["case_id"]: r for r in res.json()["results"]}
    assert results[a.id]["status"] == "refused" and results[a.id]["code"] == "stale_case"
    assert results[b.id]["status"] == "applied"
    db_session.expire_all()
    assert db_session.get(ReconciliationCase, a.id).status == "open"
    assert db_session.get(ReconciliationCase, b.id).status == "dismissed"


def test_apply_batch_two_statements(client, seed, db_session, run):
    from tests.integration.statement_fixtures import OCT
    account = _bank(seed, db_session)
    s1, _, _ = _submit(db_session, run, account, [_line(1, DAY, "放款還款", -3865, "withdrawal")], kind="bank")
    s2, _, _ = _submit(db_session, run, account, [_line(1, date(2026, 10, 3), "放款還款", -3865, "withdrawal")], kind="bank", period=OCT)
    cases = _open_lines(db_session, s1.id) + _open_lines(db_session, s2.id)
    res = _apply(client, cases, "dismiss", answer="忽略", learn={"amount_exact": False})
    assert [r["status"] for r in res.json()["results"]] == ["applied", "applied"]
    # final review B3: the same pattern/sign across both statements teaches exactly one rule
    from sqlalchemy import select
    from app.models import ReconciliationOwnerRule
    assert res.json()["rule_id"] is not None
    (rule,) = db_session.execute(select(ReconciliationOwnerRule)).scalars().all()
    assert rule.id == res.json()["rule_id"] and rule.action == "dismiss"


def test_apply_rejects_mixed_questions_and_unoffered_buttons(client, seed, db_session, run):
    account = _bank(seed, db_session)
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "他行轉入", 500, "transfer_in"),
                                                    _line(2, DAY, "店", -20, "withdrawal")], kind="bank")
    cases = _open_lines(db_session, stmt.id)
    mixed = _apply(client, cases, "dismiss")
    assert mixed.status_code == 422 and "mixed questions" in mixed.text
    transfer = next(c for c in cases if (c.context or {}).get("hint") == "needs_peer")
    unoffered = _apply(client, [transfer], "record", {"category_id": 1})
    assert unoffered.status_code == 422 and "not offered for transfer" in unoffered.text


def test_apply_resend_replays_every_member(client, seed, db_session, run):
    from sqlalchemy import func, select
    from app.models import LedgerEntry, ReconciliationAudit, ReconciliationOwnerRule
    account = _bank(seed, db_session)
    food = seed.category("飲食")
    db_session.commit()
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "店", -10, "withdrawal"),
                                                    _line(2, DAY, "店", -10, "withdrawal")], kind="bank")
    cases = _open_lines(db_session, stmt.id)
    first = _apply(client, cases, "record", {"category_id": food.id}, answer="記為支出 飲食", learn={"amount_exact": True})
    again = _apply(client, cases, "record", {"category_id": food.id}, answer="記為支出 飲食", learn={"amount_exact": True})
    assert first.status_code == again.status_code == 200
    assert [r["status"] for r in again.json()["results"]] == ["replayed", "replayed"]
    assert [r["action_id"] for r in again.json()["results"]] == [r["action_id"] for r in first.json()["results"]]
    assert first.json()["rule_id"] is not None
    assert again.json()["rule_id"] is None and again.json()["rule_error"] is None  # an all-replayed resend learns nothing
    assert db_session.execute(select(func.count()).select_from(LedgerEntry).where(LedgerEntry.account_id == account.id)).scalar_one() == 2
    assert db_session.execute(select(func.count()).select_from(ReconciliationOwnerRule)).scalar_one() == 1

    def events(name):
        return db_session.execute(select(func.count()).select_from(ReconciliationAudit)
                                  .where(ReconciliationAudit.event == name)).scalar_one()

    assert events("inbox_answer") == 2 and events("action_replayed") == 2


def test_apply_closed_member_is_refused_while_the_open_one_applies(client, seed, db_session, run):
    account = _bank(seed, db_session)
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "甲", -10, "withdrawal"),
                                                    _line(2, DAY, "乙", -20, "withdrawal")], kind="bank")
    a, b = sorted(_open_lines(db_session, stmt.id), key=lambda c: c.line_id)
    closed = client.post(f"/reconciliation/cases/{a.id}/dismiss", headers=S, json={"note": "elsewhere"})
    assert closed.status_code == 201
    res = _apply(client, [a, b], "dismiss", answer="忽略")  # a's version as rendered before the other session closed it
    assert res.status_code == 200
    results = {r["case_id"]: r for r in res.json()["results"]}
    assert results[a.id]["status"] == "refused" and results[a.id]["code"] == "case_closed"  # step 3b, before the engine
    assert results[b.id]["status"] == "applied"


def test_apply_needs_write_scope(client, seed, db_session, run):
    account = _bank(seed, db_session)
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "店", -20, "withdrawal")], kind="bank")
    (case,) = _open_lines(db_session, stmt.id)
    assert _apply(client, [case], "dismiss", headers=H).status_code == 403


# --- learning rules (spec §6.2) -------------------------------------------------------------------------------------

def test_learn_creates_a_rule_with_the_exact_amount(client, seed, db_session, run):
    from app.models import ReconciliationOwnerRule
    from sqlalchemy import select
    account = _bank(seed, db_session)
    food = seed.category("飲食")
    db_session.commit()
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "放款還款 0903", -3865, "withdrawal"),
                                                    _line(2, date(2026, 9, 25), "放款還款 0925", -3865, "withdrawal")], kind="bank")
    cases = _open_lines(db_session, stmt.id)
    res = _apply(client, cases, "record", {"category_id": food.id, "name": "信貸"}, learn={"amount_exact": True})
    assert res.status_code == 200, res.text
    rule = db_session.get(ReconciliationOwnerRule, res.json()["rule_id"])
    assert (rule.account_id, rule.line_kind, rule.merchant_pattern, rule.flow_sign) == (account.id, "withdrawal", "放款還款", "-")
    assert rule.amount == Decimal("-3865.0000") and rule.action == "record"
    assert rule.params == {"category_id": food.id, "name": "信貸"} and rule.enabled is True
    assert [r["status"] for r in res.json()["results"]] == ["applied", "applied"]
    assert client.get("/reconciliation/owner-rules", headers=S).json()[0]["id"] == rule.id


def test_learn_without_exact_amount_and_duplicate_updates(client, seed, db_session, run):
    from app.models import ReconciliationOwnerRule
    from sqlalchemy import func, select
    account = _bank(seed, db_session)
    a = seed.category("甲")
    b = seed.category("乙")
    db_session.commit()
    s1, _, _ = _submit(db_session, run, account, [_line(1, DAY, "店", -10, "withdrawal")], kind="bank")
    (c1,) = _open_lines(db_session, s1.id)
    r1 = _apply(client, [c1], "record", {"category_id": a.id}, learn={"amount_exact": False}).json()["rule_id"]
    from tests.integration.statement_fixtures import OCT
    s2, _, _ = _submit(db_session, run, account, [_line(1, date(2026, 10, 3), "店", -99, "withdrawal")], kind="bank", period=OCT)
    (c2,) = _open_lines(db_session, s2.id)
    r2 = _apply(client, [c2], "record", {"category_id": b.id}, learn={"amount_exact": False}).json()["rule_id"]
    assert r1 == r2
    assert db_session.execute(select(func.count()).select_from(ReconciliationOwnerRule)).scalar_one() == 1
    db_session.expire_all()
    assert db_session.get(ReconciliationOwnerRule, r1).params == {"category_id": b.id}
    assert db_session.get(ReconciliationOwnerRule, r1).amount is None


def test_learn_refuses_mismatched_members_before_applying(client, seed, db_session, run):
    account = _bank(seed, db_session)
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "甲", -10, "withdrawal"),
                                                    _line(2, DAY, "乙", -10, "withdrawal")], kind="bank")
    cases = _open_lines(db_session, stmt.id)
    res = _apply(client, cases, "dismiss", learn={"amount_exact": True})
    assert res.status_code == 422 and "rule_pattern_mismatch" in res.text
    db_session.expire_all()
    assert all(db_session.get(ReconciliationCase, c.id).status == "open" for c in cases)


def test_learn_refuses_cross_account_and_cross_amount_members(client, seed, db_session, run):
    other = _bank(seed, db_session, "別戶")
    account = _bank(seed, db_session)
    s1, _, _ = _submit(db_session, run, account, [_line(1, DAY, "店", -10, "withdrawal")], kind="bank")
    s2, _, _ = _submit(db_session, run, other, [_line(1, DAY, "店", -10, "withdrawal")], kind="bank")
    from tests.integration.statement_fixtures import OCT
    (a,) = _open_lines(db_session, s1.id)
    (b,) = _open_lines(db_session, s2.id)

    def still_open(*cases):
        db_session.expire_all()
        return all(db_session.get(ReconciliationCase, c.id).status == "open" for c in cases)

    res = _apply(client, [a, b], "dismiss", learn={"amount_exact": True})
    assert res.status_code == 422 and "rule_pattern_mismatch" in res.text and still_open(a, b)
    s3, _, _ = _submit(db_session, run, account, [_line(1, date(2026, 10, 3), "店", -99, "withdrawal")], kind="bank", period=OCT)
    (c,) = _open_lines(db_session, s3.id)
    res = _apply(client, [a, c], "dismiss", learn={"amount_exact": True})
    assert res.status_code == 422 and "rule_pattern_mismatch" in res.text and still_open(a, c)
    assert _apply(client, [a, c], "dismiss", learn={"amount_exact": False}).status_code == 200  # same pattern, amounts may differ
    assert still_open(b)


def test_reteaching_replaces_the_action(client, seed, db_session, run):
    """Same key, new answer → the same row with the new action/params (both directions). Task 6 adds the test
    that the replacement rule actually books/dismisses the next line."""
    from app.models import ReconciliationOwnerRule
    from tests.integration.statement_fixtures import OCT
    account = _bank(seed, db_session)
    food = seed.category("飲食")
    db_session.commit()
    s1, _, _ = _submit(db_session, run, account, [_line(1, DAY, "店", -10, "withdrawal")], kind="bank")
    (c1,) = _open_lines(db_session, s1.id)
    rid = _apply(client, [c1], "dismiss", learn={"amount_exact": False}).json()["rule_id"]
    s2, _, _ = _submit(db_session, run, account, [_line(1, date(2026, 10, 3), "店", -10, "withdrawal")], kind="bank", period=OCT)
    (c2,) = _open_lines(db_session, s2.id)
    rid2 = _apply(client, [c2], "record", {"category_id": food.id}, learn={"amount_exact": False}).json()["rule_id"]
    assert rid2 == rid
    db_session.expire_all()
    rule = db_session.get(ReconciliationOwnerRule, rid)
    assert rule.action == "record" and rule.params == {"category_id": food.id}
    s3, _, _ = _submit(db_session, run, account, [_line(2, date(2026, 11, 4), "店", -10, "withdrawal")], kind="bank",
                       period=(date(2026, 11, 1), date(2026, 11, 30)))
    (c3,) = _open_lines(db_session, s3.id)
    assert _apply(client, [c3], "dismiss", learn={"amount_exact": False}).json()["rule_id"] == rid
    db_session.expire_all()
    assert db_session.get(ReconciliationOwnerRule, rid).action == "dismiss" and db_session.get(ReconciliationOwnerRule, rid).params == {}


def test_learn_null_amount_key_is_unique(client, seed, db_session, run, pg_engine):
    """Review Must 2: two sessions learning the same NULL-amount key end with one row. s2's insert waits on s1's
    uncommitted row (ON CONFLICT), so it runs on a thread while the main thread commits s1."""
    import threading
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session
    from app.models import ReconciliationOwnerRule
    from app.services import owner_rule_service as ors
    account = _bank(seed, db_session)
    stmt, (line,), _ = _submit(db_session, run, account, [_line(1, DAY, "店", -10, "withdrawal")], kind="bank")
    (case,) = _open_lines(db_session, stmt.id)
    key = ors.rule_key_for(db_session, [case], [line], amount_exact=False)
    assert key.amount is None
    db_session.commit()  # end the read transaction before the two writers start
    learned: dict = {}

    def second():
        try:
            learned["s2"] = ors.learn(s2, question="bank_only", button="dismiss", key=key, params={},
                                      created_from_case_id=case.id).id
        except Exception as exc:  # surfaced by the assertion below
            learned["error"] = exc

    with Session(pg_engine) as s1, Session(pg_engine) as s2:
        learned["s1"] = ors.learn(s1, question="bank_only", button="dismiss", key=key, params={},
                                  created_from_case_id=case.id).id
        worker = threading.Thread(target=second)
        worker.start()
        worker.join(0.5)
        assert worker.is_alive()  # ON CONFLICT: s2 waits for s1's uncommitted row
        s1.commit()
        worker.join(10)
        assert not worker.is_alive() and "error" not in learned, learned.get("error")
        s2.commit()  # then updates the same row
    assert learned["s1"] == learned["s2"]
    assert db_session.execute(select(func.count()).select_from(ReconciliationOwnerRule)).scalar_one() == 1


def test_learn_refuses_empty_pattern(client, seed, db_session, run):
    account = _bank(seed, db_session)
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "20260903", -10, "withdrawal")], kind="bank")
    (case,) = _open_lines(db_session, stmt.id)
    res = _apply(client, [case], "dismiss", learn={"amount_exact": True})
    assert res.status_code == 422 and "rule_pattern_empty" in res.text


def test_learn_is_skipped_when_a_member_is_refused(client, seed, db_session, run):
    account = _bank(seed, db_session)
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "店", -10, "withdrawal"),
                                                    _line(2, DAY, "店", -10, "withdrawal")], kind="bank")
    a, b = _open_lines(db_session, stmt.id)
    stale = type("Ref", (), {"id": a.id, "version": a.version + 5})
    res = _apply(client, [stale, b], "dismiss", learn={"amount_exact": True})
    assert res.status_code == 200 and res.json()["rule_id"] is None


def test_accept_bank_amount_rule_has_no_amount(client, seed, db_session, run):
    from app.models import ReconciliationOwnerRule
    account = _bank(seed, db_session)
    seed.entry(account, "-879", day=DAY, merchant="卡費")
    db_session.commit()
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "卡費", -888, "withdrawal")], kind="bank")
    (case,) = [c for c in _cases(db_session, stmt.id, "open") if c.kind == "amount_delta"]
    res = _apply(client, [case], "accept_bank_amount", learn={"amount_exact": True})
    assert res.status_code == 200, res.text
    rule = db_session.get(ReconciliationOwnerRule, res.json()["rule_id"])
    assert rule.action == "accept_bank_amount" and rule.amount is None and rule.params == {}


def test_apply_checks_params_up_front_and_judges_newer_members_alone(client, seed, db_session, run):
    """Task 4 review carry-overs: a missing param is a 422 before anything applies; a member at a newer version is
    left out of the mixed-question check and refused on its own as stale_case."""
    account = _bank(seed, db_session)
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "他行轉入", 500, "transfer_in"),
                                                    _line(2, DAY, "店", -20, "withdrawal")], kind="bank")
    cases = _open_lines(db_session, stmt.id)
    transfer = next(c for c in cases if (c.context or {}).get("hint") == "needs_peer")
    shop = next(c for c in cases if c.id != transfer.id)
    res = _apply(client, [shop], "record", {})
    assert res.status_code == 422 and "category_id required" in res.text
    res = _apply(client, [shop], "match_candidate", {"entry_ids": {}})
    assert res.status_code == 422 and "entry_id required" in res.text
    newer = type("Ref", (), {"id": transfer.id, "version": transfer.version + 1})
    res = _apply(client, [newer, shop], "dismiss")
    assert res.status_code == 200, res.text
    assert {r["case_id"]: (r["status"], r["code"]) for r in res.json()["results"]} == {
        transfer.id: ("refused", "stale_case"), shop.id: ("applied", None)}


def test_learn_failure_after_the_members_applied_is_a_rule_error(client, seed, db_session, run, monkeypatch):
    from app.services import owner_rule_service
    from app.services.errors import CodedValidationError

    def broken(*args, **kwargs):
        raise CodedValidationError("learn", "not_learnable")

    monkeypatch.setattr(owner_rule_service, "learn", broken)
    account = _bank(seed, db_session)
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "店", -10, "withdrawal")], kind="bank")
    (case,) = _open_lines(db_session, stmt.id)
    res = _apply(client, [case], "dismiss", learn={"amount_exact": True})
    assert res.status_code == 200, res.text
    assert res.json()["rule_id"] is None and res.json()["rule_error"] == "not_learnable"
    assert [r["status"] for r in res.json()["results"]] == ["applied"]
    db_session.expire_all()
    assert db_session.get(ReconciliationCase, case.id).status == "dismissed"


def test_resend_after_disabling_or_deleting_the_rule_learns_nothing(client, seed, db_session, run):
    """Task 5 review carry-over: a delayed retry whose every member replays must not re-enable a rule the owner
    disabled since, nor re-create one the owner deleted."""
    from sqlalchemy import func, select
    from app.models import ReconciliationOwnerRule
    account = _bank(seed, db_session)
    stmt, _, _ = _submit(db_session, run, account, [_line(1, DAY, "店", -10, "withdrawal")], kind="bank")
    cases = _open_lines(db_session, stmt.id)
    first = _apply(client, cases, "dismiss", answer="忽略", learn={"amount_exact": True})
    rule_id = first.json()["rule_id"]
    assert rule_id is not None
    assert client.patch(f"/reconciliation/owner-rules/{rule_id}", headers=S, json={"enabled": False}).status_code == 200
    again = _apply(client, cases, "dismiss", answer="忽略", learn={"amount_exact": True})
    assert [r["status"] for r in again.json()["results"]] == ["replayed"] and again.json()["rule_id"] is None
    db_session.expire_all()
    assert db_session.get(ReconciliationOwnerRule, rule_id).enabled is False
    assert client.delete(f"/reconciliation/owner-rules/{rule_id}", headers=S).status_code == 204
    _apply(client, cases, "dismiss", answer="忽略", learn={"amount_exact": True})
    assert db_session.execute(select(func.count()).select_from(ReconciliationOwnerRule)).scalar_one() == 0


def test_actions_list_carries_label_and_answer(client, seed, db_session, run):
    from sqlalchemy import select
    from app.models import ReconciliationOwnerRule
    from app.services import owner_rule_service as ors
    from tests.integration.statement_fixtures import OCT
    account = _bank(seed, db_session)
    food = seed.category("飲食")
    db_session.commit()
    s1, _, _ = _submit(db_session, run, account, [_line(1, DAY, "店", -10, "withdrawal")], kind="bank")
    (c1,) = _open_lines(db_session, s1.id)
    _apply(client, [c1], "record", {"category_id": food.id}, answer="記為支出 飲食", learn={"amount_exact": False})
    s2, _, _ = _submit(db_session, run, account, [_line(1, date(2026, 10, 3), "店", -10, "withdrawal")], kind="bank", period=OCT)
    ors.run_rules_safe(db_session, s2.id)
    rows = client.get("/reconciliation/actions", headers=S).json()
    by_case = {r["case_id"]: r for r in rows}
    mine = by_case[c1.id]
    assert mine["label"] == "spa" and mine["answer"] == "記為支出 飲食"
    (c2,) = _cases(db_session, s2.id, "resolved")
    rule_id = db_session.execute(select(ReconciliationOwnerRule.id)).scalar_one()
    assert by_case[c2.id]["label"] == f"rule:{rule_id}" and by_case[c2.id]["answer"] is None
    # final review B2: each row carries its case's current line so a 已處理 row can be identified
    assert mine["case_id"] == c1.id and by_case[c2.id]["case_id"] == c2.id
    assert mine["line"] == {"date": "2026-09-03", "merchant": "店", "amount": "-10.0000"}
    assert by_case[c2.id]["line"] == {"date": "2026-10-03", "merchant": "店", "amount": "-10.0000"}


def test_transfer_delta_item_is_amount_differs_with_the_transfer_field_and_no_accept_button(pair, client, db_session):
    item = next(i for i in _items(_inbox(client), "amount_differs") if i["case_id"] == _delta(db_session, pair.cstmt).id)
    assert item["actions"] == ["match_candidate", "dismiss"]
    assert item["transfer"] == {"adjust_transfer": {"entry_id": pair.in_leg.id, "line_id": pair.cline.id,
                                                    "candidate_entry_ids": [pair.in_leg.id],
                                                    "legs": [_leg(pair.in_leg.id, "卡", "銀行", "in")]},
                                "pair_transfer": None}


def _leg(entry_id, account, counter, direction):
    return {"entry_id": entry_id, "account_name": account, "counter_account_name": counter, "direction": direction}


def test_needs_peer_item_lists_peer_candidates(orphan_pair, client, db_session):
    item = next(i for i in _items(_inbox(client), "transfer")
                if i["case_id"] == _needs_peer(db_session, orphan_pair.cstmt).id)
    assert item["actions"] == ["match_candidate", "dismiss"]
    assert item["transfer"]["pair_transfer"] == {"peer_candidates": [
        {"line_id": orphan_pair.bline.id, "statement_id": orphan_pair.bstmt.id, "account_name": "銀行",
         "posted_date": "2026-09-05", "amount": "-20000.0000"}]}


def test_items_without_transfer_actions_carry_a_null_transfer_field(client, seed, db_session, run):
    account = _bank(seed, db_session)
    _submit(db_session, run, account, [_line(1, DAY, "咖啡", -50, "withdrawal")], kind="bank")
    items = _items(_inbox(client))
    assert items and all(i["transfer"] is None for i in items)


def test_ambiguous_item_offers_adjust_transfer_over_its_transfer_leg_candidates(pair, seed, db_session, client):
    from tests.integration.statement_fixtures import _transfer
    _, second_in = _transfer(seed, pair.bank, pair.card, "20050", date(2026, 9, 5))
    plain = seed.entry(pair.card, "20060", kind="income", day=date(2026, 9, 5))
    db_session.commit()
    case = _ambiguous_case(db_session, pair.cstmt, pair.cline, [pair.in_leg, plain, second_in])
    item = next(i for i in _items(_inbox(client)) if i["case_id"] == case.id)
    assert item["transfer"]["adjust_transfer"] == {"entry_id": None, "line_id": pair.cline.id,
                                                   "candidate_entry_ids": [pair.in_leg.id, second_in.id],
                                                   "legs": [_leg(pair.in_leg.id, "卡", "銀行", "in"),
                                                            _leg(second_in.id, "卡", "銀行", "in")]}


def test_adjust_transfer_leg_without_a_single_peer_has_no_counter_account(pair, seed, db_session, client):
    """#433: `peer_leg` finds no single other leg (here a lone leg in its own group) → no counter account."""
    lone = seed.entry(pair.card, "20050", kind="transfer_in", day=date(2026, 9, 5), transfer_group_id=uuid.uuid4())
    db_session.commit()
    case = _ambiguous_case(db_session, pair.cstmt, pair.cline, [pair.in_leg, lone])
    item = next(i for i in _items(_inbox(client)) if i["case_id"] == case.id)
    assert item["transfer"]["adjust_transfer"]["legs"] == [_leg(pair.in_leg.id, "卡", "銀行", "in"),
                                                           _leg(lone.id, "卡", None, "in")]


def test_adjust_transfer_leg_of_another_kind_takes_its_direction_from_the_amount_sign(pair, seed, db_session,
                                                                                      client):
    """#433 / AGENT-593 finding 1: a grouped entry of another kind (a MOZE refund keeps its transfer group) is still
    listed; its direction is the amount sign and the inbox does not fail."""
    group = uuid.uuid4()
    odd = seed.entry(pair.card, "-100", kind="refund", day=date(2026, 9, 5), transfer_group_id=group)
    seed.entry(pair.bank, "100", kind="transfer_in", day=date(2026, 9, 5), transfer_group_id=group)
    db_session.commit()
    case = _ambiguous_case(db_session, pair.cstmt, pair.cline, [pair.in_leg, odd])
    item = next(i for i in _items(_inbox(client)) if i["case_id"] == case.id)  # `_inbox` asserts the 200
    assert item["transfer"]["adjust_transfer"]["legs"] == [_leg(pair.in_leg.id, "卡", "銀行", "in"),
                                                           _leg(odd.id, "卡", "銀行", "out")]


# --- #433: the action response names the peer case a transfer action resolved ---------------------------------------

def _post(client, case, action, params):
    return client.post(f"/reconciliation/cases/{case.id}/actions", headers=S,
                       json={"action": action, "params": params})


def test_adjust_transfer_response_names_the_peer_case_it_resolved(pair, client, db_session):
    peer = _delta(db_session, pair.bstmt)
    assert peer is not None
    res = _post(client, _delta(db_session, pair.cstmt), "adjust_transfer", _adjust(pair))
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["peer_case_id"] == peer.id
    resolved = _fresh(db_session, ReconciliationCase, peer.id)
    assert (resolved.status, resolved.resolved_action_id) == ("resolved", body["id"])


def test_adjust_transfer_response_peer_case_is_null_without_an_open_peer_case(pair, client, db_session):
    peer = _delta(db_session, pair.bstmt)
    assert client.post(f"/reconciliation/cases/{peer.id}/dismiss", headers=S,
                       json={"note": "elsewhere"}).status_code == 201
    res = _post(client, _delta(db_session, pair.cstmt), "adjust_transfer", _adjust(pair))
    assert res.status_code == 201, res.text
    assert res.json()["peer_case_id"] is None


def test_pair_transfer_response_names_the_peer_case_it_resolved(orphan_pair, client, db_session):
    peer = _needs_peer(db_session, orphan_pair.bstmt)
    res = _post(client, _needs_peer(db_session, orphan_pair.cstmt), "pair_transfer", _pair_params(orphan_pair.bline))
    assert res.status_code == 201, res.text
    assert res.json()["peer_case_id"] == peer.id


def test_replayed_transfer_action_returns_the_same_peer_case_id(pair, client, db_session):
    case = _delta(db_session, pair.cstmt)
    first = _post(client, case, "adjust_transfer", _adjust(pair))
    assert first.status_code == 201, first.text
    second = _post(client, case, "adjust_transfer", _adjust(pair))
    assert second.status_code == 200, second.text
    assert second.json()["replayed"] is True and second.json()["id"] == first.json()["id"]
    assert second.json()["peer_case_id"] == first.json()["peer_case_id"] is not None


def test_other_actions_and_the_action_list_carry_peer_case_id(pair, client, db_session):
    case = _delta(db_session, pair.cstmt)
    applied = _post(client, case, "adjust_transfer", _adjust(pair)).json()
    reverted = client.post(f"/reconciliation/actions/{applied['id']}/revert", headers=S)
    assert reverted.status_code == 201, reverted.text
    assert reverted.json()["action"] == "revert" and reverted.json()["peer_case_id"] is None
    rows = {r["id"]: r for r in client.get("/reconciliation/actions", headers=S,
                                           params={"case_id": case.id}).json()}
    assert rows[applied["id"]]["peer_case_id"] == applied["peer_case_id"] is not None  # stored, kept after revert
    assert rows[reverted.json()["id"]]["peer_case_id"] is None
    dismissed = client.post(f"/reconciliation/cases/{case.id}/dismiss", headers=S, json={"note": "x"})
    assert dismissed.status_code == 201, dismissed.text
    assert dismissed.json()["peer_case_id"] is None


# --- group candidates (group-entries spec §3) ---------------------------------------------------------------------

def _group_pair(seed, db, run, *, line_day=GDAY, extra_lines=()):
    """晚餐 -300 and 代墊晚餐 -280 on GDAY; the card prints one 580 line (hinted `group_candidates`) after `extra_lines`."""
    card = _card(seed, db)
    friend = seed.counterparty("阿明")
    a = seed.entry(card, "-300", day=GDAY, name="晚餐")
    b = seed.entry(card, "-280", day=GDAY, kind="receivable", name="代墊晚餐", counterparty_id=friend.id)
    db.commit()
    lines = [*extra_lines, _line(len(extra_lines) + 1, line_day, "餐廳", 580)]
    stmt, made, _ = _submit(db, run, card, lines)
    return card, a, b, stmt, made[-1]


def test_inbox_item_carries_the_group_sets(client, seed, db_session, run):
    _, a, b, stmt, line = _group_pair(seed, db_session, run)
    (item,) = _items(_inbox(client), "bank_only")
    assert item["candidates"] == []
    assert item["group"] == {"truncated": False, "candidates": [{
        "entry_ids": [a.id, b.id], "reason": "group_sum", "residual": "0.0000",
        "members": [
            {"id": a.id, "date": GDAY.isoformat(), "title": "晚餐", "amount": "-300.0000",
             "original_amount": None, "original_currency": None},
            {"id": b.id, "date": GDAY.isoformat(), "title": "代墊晚餐", "amount": "-280.0000",
             "original_amount": None, "original_currency": None}]}]}
    assert item["group_key"] is None and item["rule_hint"] is None


def test_inbox_group_member_carries_its_original_amount(client, seed, db_session, run):
    card = _card(seed, db_session, "美元卡", currency="USD")
    fx = {"original_amount": Decimal("-3000"), "original_currency": "JPY", "fx_rate": Decimal("0.00639"),
          "fx_source": "fx_api"}
    a = seed.entry(card, "-19.17", day=GDAY, name="車票", **fx)
    b = seed.entry(card, "-19.17", day=GDAY, name="代墊車票", **fx)
    db_session.commit()
    _submit(db_session, run, card, [_line(1, GDAY, "YAMANEKO RAIL", Decimal("38.40"),
                                          foreign_amount=Decimal("-6000"), foreign_currency="JPY")])
    (item,) = _items(_inbox(client), "bank_only")
    (cand,) = item["group"]["candidates"]
    assert cand["reason"] == "group_foreign" and cand["entry_ids"] == [a.id, b.id]
    assert [(m["id"], m["amount"], m["original_amount"], m["original_currency"]) for m in cand["members"]] == [
        (a.id, "-19.1700", "-3000.0000", "JPY"), (b.id, "-19.1700", "-3000.0000", "JPY")]


def test_inbox_item_without_the_hint_has_no_group(client, seed, db_session, run):
    card = _card(seed, db_session)
    _submit(db_session, run, card, [_line(1, GDAY, "餐廳", 580)])
    (item,) = _items(_inbox(client), "bank_only")
    assert item["group"] is None and item["group_key"] is not None


def test_inbox_group_drops_a_set_whose_member_is_gone(client, seed, db_session, run):
    _, a, b, stmt, line = _group_pair(seed, db_session, run)
    case = next(c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id)
    case.candidates = [*case.candidates, {"entry_ids": [a.id, 999999999], "reason": "group_sum", "residual": "0.0000"}]
    db_session.commit()
    (item,) = _items(_inbox(client), "bank_only")
    assert [c["entry_ids"] for c in item["group"]["candidates"]] == [[a.id, b.id]]


def test_inbox_batch_record_never_takes_a_group_item(client, seed, db_session, run):
    """Three lines of one merchant and amount: two far from the entries (plain bank_only, one merged card), the third on
    their day (hinted: stands alone)."""
    food = seed.category("飲食")
    far = [_line(1, date(2026, 9, 20), "餐廳", 580), _line(2, date(2026, 9, 25), "餐廳", 580)]
    card, a, b, stmt, line = _group_pair(seed, db_session, run, extra_lines=far)
    items = _items(_inbox(client), "bank_only")
    by_line = {i["line"]["id"]: i for i in items}
    plain = [i for i in items if i["line"]["id"] != line.id]
    hinted = by_line[line.id]
    assert len(plain) == 2 and plain[0]["group_key"] is not None and plain[0]["group_key"] == plain[1]["group_key"]
    assert hinted["group_key"] is None and hinted["group"] is not None
    cases = {c.line_id: c for c in _cases(db_session, stmt.id, "open")}
    res = _apply(client, [cases[i["line"]["id"]] for i in plain], "record", {"category_id": food.id}, answer="記為支出")
    assert res.status_code == 200, res.text
    assert [r["status"] for r in res.json()["results"]] == ["applied", "applied"]
    db_session.expire_all()
    still = db_session.get(ReconciliationCase, cases[line.id].id)
    assert still.status == "open" and (still.context or {}).get("hint") == "group_candidates"
    from app.models import LedgerEntry
    from sqlalchemy import select
    booked = db_session.execute(select(LedgerEntry).where(LedgerEntry.account_id == card.id,
                                                          LedgerEntry.source == "statement")).scalars().all()
    assert len(booked) == 2 and {e.posted_date for e in booked} == {date(2026, 9, 20), date(2026, 9, 25)}


def test_group_entries_in_either_order_is_one_request(client, seed, db_session, run):
    _, a, b, stmt, line = _group_pair(seed, db_session, run)
    case = next(c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id)
    first = _post(client, case, "group_entries", {"entry_ids": [b.id, a.id]})
    assert first.status_code == 201, first.text
    assert first.json()["params"] == {"entry_ids": sorted([a.id, b.id])}
    again = _post(client, case, "group_entries", {"entry_ids": [a.id, b.id]})
    assert again.status_code == 200, again.text
    assert (again.json()["id"], again.json()["replayed"]) == (first.json()["id"], True)


def test_inbox_group_carries_truncated(client, seed, db_session, run):
    card = _card(seed, db_session)
    for _ in range(4):  # C(4, 2) = 6 pairs of 580: five listed, the context says more exist
        seed.entry(card, "-290", day=GDAY)
    db_session.commit()
    _submit(db_session, run, card, [_line(1, GDAY, "餐廳", 580)])
    (item,) = _items(_inbox(client), "bank_only")
    assert item["group"]["truncated"] is True and len(item["group"]["candidates"]) == 5


def test_inbox_proposed_group_item_keeps_its_sets(client, seed, db_session, run):
    _, a, b, stmt, line = _group_pair(seed, db_session, run)
    case = next(c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id)
    res = client.post(f"/reconciliation/cases/{case.id}/proposals", headers=H, json={
        "action": "group_entries", "params": {"entry_ids": [a.id, b.id]}, "rationale": "the pair adds up",
        "confidence": "0.8"})
    assert res.status_code == 201, res.text
    (item,) = _items(_inbox(client), "proposed")
    assert item["proposal"]["action"] == "group_entries"
    assert [c["entry_ids"] for c in item["group"]["candidates"]] == [[a.id, b.id]]
    assert item["group_key"] is None and item["rule_hint"] is None


# --- the foreign group's difference after group_entries (the owner picks the member that absorbs it) ---------------

JPY_3000 = {"original_amount": Decimal("-3000"), "original_currency": "JPY", "fx_rate": Decimal("0.00639"),
            "fx_source": "fx_api"}


def test_inbox_foreign_group_case_lists_its_members_to_adjust(client, seed, db_session, run):
    card = _card(seed, db_session, "美元卡", currency="USD")
    friend = seed.counterparty("示範友人")
    a = seed.entry(card, "-19.17", day=GDAY, name="車票", **JPY_3000)
    b = seed.entry(card, "-19.17", day=GDAY, kind="receivable", name="代墊車票", counterparty_id=friend.id, **JPY_3000)
    db_session.commit()
    stmt, (line,), _ = _submit(db_session, run, card, [_line(1, GDAY, "YAMANEKO RAIL", Decimal("38.40"),
                                                             foreign_amount=Decimal("-6000"), foreign_currency="JPY")])
    case = next(c for c in _cases(db_session, stmt.id, "open") if c.line_id == line.id)
    assert _post(client, case, "group_entries", {"entry_ids": [a.id, b.id]}).status_code == 201
    group_id = _fresh(db_session, LedgerEntry, a.id).group_id
    (item,) = _items(_inbox(client), "amount_differs")
    assert item["line"]["id"] == line.id and item["entry"] is None
    assert item["actions"] == ["adjust_amount", "match_candidate", "dismiss"]  # never the one-tap accept_bank_amount

    def member(entry, title):
        return {"entry_id": entry.id, "date": GDAY.isoformat(), "title": title, "amount": "-19.1700",
                "reason": "foreign", "residual": "-0.0600", "date_distance": None, "group_id": group_id,
                "original_amount": "-3000.0000", "original_currency": "JPY"}
    assert item["candidates"] == [member(a, "車票"), member(b, "代墊車票")]
    assert item["group"] is None and item["group_key"] is None and item["rule_hint"] is None
