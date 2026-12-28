"""The bodies of the merge / release routes, as the app receives them, kept as files both test suites read.

The app reads these bodies strictly (`frontend/src/app/components/accounting/merge-release.ts`): a body it cannot
vouch for shows no figure and no confirm button. Its own specs build bodies by hand, so they cannot tell when the
service starts to answer something the parser refuses. This module produces the real answers for the cases the two
screens meet and compares each with `contracts/merge-release/<scenario>.contract.json` at the repository root; the
app's `merge-release-contract.spec.ts` loads the same files and requires that its parsers and sentences take every
one. A change of a body therefore fails here (the file drifted), and a regenerated file the parser refuses fails
there.

Regenerate after an intended change of a body: run this module with `MERGE_RELEASE_CONTRACT_WRITE=1`, then run the
app's contract spec and commit the files with the change.

The files are stable because every test starts from empty tables with every sequence restarted
(`db_session`: `TRUNCATE … RESTART IDENTITY`), each scenario creates its rows in a fixed order, and every date is a
constant: the ids, and with them the confirmation codes (a hash of ids), are the same on every run. The one value
that differs per request, the error body's `trace_id`, is blanked. Fixtures are fictional."""

import json
import os
from datetime import date
from pathlib import Path

import pytest

from tests.integration.settlement_fixtures import (  # noqa: F401  (portfolio_stub is a fixture)
    dividend_line, dividend_row, portfolio_stub, settlement_bank, submit_bank,
)
from tests.integration.statement_fixtures import _active, _card, _cases, _line, _submit, run  # noqa: F401
from tests.integration.test_merge_release import (  # noqa: F401  (joined, two_matched are fixtures)
    DAY, confirming, joined, merge, owned, release, two_matched,
)
from tests.integration.test_release_preview import (  # noqa: F401  (the rest are fixtures)
    SETTLE_DAY, added, ask, beside_a_dividend, confirm, confirm_with, elsewhere, gone, listed,
    matched_group, owner_recorded, preview,
)

FOLDER = Path(__file__).resolve().parents[4] / "contracts" / "merge-release"
SUFFIX = ".contract.json"
INDEX = "index"
WRITE_ENV = "MERGE_RELEASE_CONTRACT_WRITE"
SCENARIOS: list[str] = []  # every scenario a test of this module records, in the order the tests are written


def records(*names: str):
    """Mark a test with the scenarios it records. The names join `SCENARIOS`, and the `contract` fixture fails the
    test unless it recorded exactly these: a listed scenario always has a test that still produces it."""
    SCENARIOS.extend(names)
    return pytest.mark.records(*names)


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _check(name: str, produced) -> None:
    path = FOLDER / f"{name}{SUFFIX}"
    if os.environ.get(WRITE_ENV) == "1":
        FOLDER.mkdir(parents=True, exist_ok=True)
        path.write_text(_dump(produced), encoding="utf-8")
        return
    assert path.exists(), f"{path} is missing; run this module with {WRITE_ENV}=1 and commit the file"
    kept = json.loads(path.read_text(encoding="utf-8"))
    assert produced == kept, (
        f"the service's answer for `{name}` is no longer the one in {path.name}. If the change is meant, run this "
        f"module with {WRITE_ENV}=1, then the app's merge-release-contract.spec.ts, and commit the files.")


@pytest.fixture
def contract(request):
    """`contract(name, about, response)`: the response as the app receives it, compared with (or written to) the
    scenario's file. For a coded 409 the file also carries the code and the detail parsed, for the reader of the
    file; `body` is the wire."""
    done: list[str] = []

    def record(name: str, about: str, response) -> dict:
        body = response.json()
        if isinstance(body, dict) and "trace_id" in body:
            body = {**body, "trace_id": None}  # random per request
        sent = response.request
        produced = {"scenario": name, "about": about,
                    "request": {"method": sent.method, "path": sent.url.path, "query": dict(sent.url.params),
                                "json": json.loads(sent.content) if sent.content else None},
                    "status": response.status_code, "body": body}
        if response.status_code == 409:
            code, _, detail = body["message"].partition(": ")
            produced["code"] = code
            produced["detail"] = json.loads(detail)
        done.append(name)
        _check(name, produced)
        return produced

    yield record
    marker = request.node.get_closest_marker("records")
    assert marker is not None and sorted(done) == sorted(marker.args), (done, marker and marker.args)


# --- merge -----------------------------------------------------------------------------------------------------------

@records("merge-409-matches-unconfirmed", "merge-201")
def test_merge_with_automatic_matches_in_the_way(client, seed, db_session, run, contract):
    """A 990 on one card and a 40 on another, each matched by the run to a line of its own statement. Merged, the
    total (1030) is within 5 % of the 990 line, so that line reads as the group; the other statement's line does
    not. The confirmation with the listed code merges and releases both."""
    card, other_card = _card(seed, db_session, "測試卡甲"), _card(seed, db_session, "測試卡乙")
    big = seed.entry(card, "-990", day=DAY, name="測試家電", merchant="測試電器行")
    small = seed.entry(other_card, "-40", day=DAY, name="測試運費", merchant="測試貨運")
    db_session.commit()
    big_id, small_id = big.id, small.id
    first, _, _ = _submit(db_session, run, card, [_line(1, DAY, "測試電器行", 990)])
    second, _, _ = _submit(db_session, run, other_card, [_line(1, DAY, "測試貨運", 40)])
    assert [c.entry_id for c in _active(db_session, first.id)] == [big_id]
    assert [c.entry_id for c in _active(db_session, second.id)] == [small_id]

    asked = contract("merge-409-matches-unconfirmed",
                     "A plain merge of two records, each matched automatically on its own statement. One line reads "
                     "as the merged group (`reads_as_group`), the other does not.",
                     merge(client, big_id, small_id))
    assert (asked["detail"]["count"], asked["detail"]["reads_as_group"], asked["detail"]["changed"]) == (2, 1, False)

    done = contract("merge-201", "The same merge confirmed with the code of that list: the new group and the matches "
                                 "it released.",
                    client.post("/splits/merge", json={"entry_ids": [big_id, small_id]},
                                params=confirming(asked["detail"]["confirm_token"])))
    assert done["status"] == 201 and len(done["body"]["released_matches"]) == 2


@records("merge-409-confirm-changed")
def test_merge_confirmed_after_the_list_changed(client, db_session, pg_engine, listed, contract):
    """One match was listed; before the confirmation arrives another record of the merge is matched too."""
    s = listed
    shown = ask(client, s, "merge")
    elsewhere(pg_engine, added(s))

    fresh = contract("merge-409-confirm-changed",
                     "A confirming merge whose code is the code of a list that is no longer the one in the way: "
                     "the list as it is now (two matches where one was listed), its own code, `changed` true.",
                     confirm_with(client, s, "merge", shown["confirm_token"]))

    assert (fresh["detail"]["changed"], fresh["detail"]["count"]) == (True, 2)
    assert fresh["detail"]["confirm_token"] != shown["confirm_token"]


@records("merge-409-confirm-gone")
def test_merge_confirmed_after_the_matches_went(client, db_session, pg_engine, listed, contract):
    s = listed
    shown = ask(client, s, "merge")
    elsewhere(pg_engine, gone(s, 0))

    fresh = contract("merge-409-confirm-gone",
                     "A confirming merge when no match is in the way any more: the empty list, its code, `changed` "
                     "true.",
                     confirm_with(client, s, "merge", shown["confirm_token"]))

    assert (fresh["detail"]["changed"], fresh["detail"]["count"], fresh["detail"]["matches"]) == (True, 0, [])


# --- release: the preview --------------------------------------------------------------------------------------------

@records("release-preview-200-fill")
def test_release_preview_without_matches(client, seed, db_session, contract):
    """Four records created newest first, with amounts in no order, merged in yet another order: the members and
    the members to fill are listed by ascending id whatever the dates, the amounts and the request say (the app
    refuses a preview that lists them otherwise)."""
    card = _card(seed, db_session, "測試卡甲")
    rows = [seed.entry(card, "-50", day=date(2026, 9, 8), name=None, merchant=None),
            seed.entry(card, "-300", day=date(2026, 9, 7), name="測試午餐", merchant="測試小館"),
            seed.entry(card, "-80", day=date(2026, 9, 6), name="測試點心", merchant=None),
            seed.entry(card, "-120", day=date(2026, 9, 5), name="  ", merchant="測試飲料店")]
    db_session.commit()
    ids = [row.id for row in rows]
    group_id = merge(client, ids[2], ids[0], ids[3], ids[1], name="測試聚餐", merchant="測試餐廳",
                     description="測試說明").json()["group_id"]

    shown = contract("release-preview-200-fill",
                     "The preview of a group of four records with no statement match: three members take the "
                     "group's name and / or merchant. The records were created newest first and merged in another "
                     "order; the lists are by ascending id.",
                     preview(client, group_id))

    assert shown["body"]["matches"] is None and shown["body"]["member_ids"] == sorted(ids)
    assert shown["body"]["would_fill"] == [{"entry_id": ids[0], "fields": ["name", "merchant"]},
                                           {"entry_id": ids[2], "fields": ["merchant"]},
                                           {"entry_id": ids[3], "fields": ["name"]}]


@records("release-preview-200-group-line", "release-409-matches-unconfirmed", "release-200")
def test_release_of_a_group_the_statement_prints_as_one_line(client, seed, db_session, run, contract):
    """A group of two records, both to be filled, printed as one line the run matched to the group as a whole: the
    preview, the plain release (which asks), and the release confirmed with the preview's code."""
    s = matched_group(client, seed, db_session, run, "whole")

    shown = contract("release-preview-200-group-line",
                     "The preview of a group printed as one statement line (matched to the group as a whole): the "
                     "line goes back to the inbox, the inbox can offer the group again, two members are filled.",
                     preview(client, s["group"]))
    (match,) = shown["body"]["matches"]["matches"]
    assert (match["group_level"], match["back_to_inbox"], match["no_group_hint"]) == (True, True, False)

    asked = contract("release-409-matches-unconfirmed",
                     "The plain release of that group: the same list as the preview's `matches`, with the same code.",
                     release(client, s["group"]))
    assert asked["detail"] == shown["body"]["matches"]

    done = contract("release-200", "The release confirmed with the preview's code: what was filled, what was "
                                   "released, and that a merge can build the group again.",
                    client.post(f"/splits/{s['group']}/release",
                                params=confirming(shown["body"]["matches"]["confirm_token"])))
    assert done["status"] == 200 and done["body"]["filled"] == shown["body"]["would_fill"]
    assert len(done["body"]["released_matches"]) == 2 and done["body"]["remergeable"] is True


@records("release-preview-200-confirmed-outside-period")
def test_release_preview_on_a_confirmed_statement_with_a_record_outside_its_period(client, seed, db_session, run,
                                                                                    confirm, contract):
    """Two members, each matched alone to its own line of a statement the owner confirmed; one of them is posted
    after the statement's period."""
    card = _card(seed, db_session, "測試卡甲")
    inside = seed.entry(card, "-120", day=date(2026, 9, 28), name="測試飲料", merchant="測試飲料店")
    late = seed.entry(card, "-300", day=date(2026, 10, 1), name="測試晚餐", merchant="測試小館")
    db_session.commit()
    inside_id, late_id, card_id = inside.id, late.id, card.id
    group_id = merge(client, inside_id, late_id, name="測試聚餐").json()["group_id"]
    db_session.expire_all()
    stmt, _, _ = _submit(db_session, run, card, [_line(1, date(2026, 9, 28), "測試飲料店", 120),
                                                 _line(2, date(2026, 9, 30), "測試小館", 300)])
    statement_id = stmt.id
    assert {c.entry_id for c in _active(db_session, statement_id)} == {inside_id, late_id}
    for case in _cases(db_session, statement_id, "open"):  # the gap of the record posted after the period
        case.status = "dismissed"
    db_session.commit()
    confirm(card_id, statement_id)

    shown = contract("release-preview-200-confirmed-outside-period",
                     "The preview of a group whose two members are each matched alone, on a statement the owner "
                     "confirmed; one record is posted after the statement's period.",
                     preview(client, group_id))

    matches = shown["body"]["matches"]
    assert (matches["count"], matches["confirmed_statements"], matches["outside_period"]) == (2, 1, 1)
    assert [m["group_level"] for m in matches["matches"]] == [False, False]


@records("release-preview-200-no-group-hint")
def test_release_preview_of_a_group_the_inbox_cannot_offer_again(client, seed, db_session, run, contract):
    """Two records, one with a fee child, printed as one line with the fee in it: the line is matched to the group
    and to the child, and the inbox does not list a member with a child as part of a set."""
    card = _card(seed, db_session, "測試卡甲")
    members = [seed.entry(card, "-300", day=DAY, name="測試晚餐").id, seed.entry(card, "-280", day=DAY, name="測試飲料").id]
    seed.entry(card, "-9", kind="fee", day=DAY, parent_entry_id=members[0])
    db_session.commit()
    group_id = merge(client, *members, name="測試聚餐").json()["group_id"]
    db_session.expire_all()
    stmt, _, _ = _submit(db_session, run, card, [_line(1, DAY, "測試餐廳", 589)])
    assert {c.group_id for c in _active(db_session, stmt.id)} == {group_id}

    shown = contract("release-preview-200-no-group-hint",
                     "The preview of a group printed as one line that the inbox cannot offer to put together again "
                     "(a member has a fee child, which the line covers too).",
                     preview(client, group_id))

    (match,) = shown["body"]["matches"]["matches"]
    assert (match["group_level"], match["back_to_inbox"], match["no_group_hint"]) == (True, True, True)


# --- refusals that name a match --------------------------------------------------------------------------------------

@records("release-409-statement-matched-action")
def test_release_of_a_group_an_owner_action_matched(client, db_session, joined, contract):
    s = joined

    refusal = contract("release-409-statement-matched-action",
                       "A release of a group the owner's reconciliation action matched to a line: the action to "
                       "revert, no automatic match beside it.",
                       release(client, s["group"]))

    assert refusal["code"] == "statement_matched" and refusal["detail"]["also_automatic"] == 0
    assert {match["action_id"] for match in refusal["detail"]["matches"]} == {s["action"]}


@records("merge-409-statement-matched-owner")
def test_merge_with_an_owner_match_beside_an_automatic_one(client, db_session, two_matched, contract):
    s = two_matched
    owned(db_session, s["y"])

    refusal = contract("merge-409-statement-matched-owner",
                       "A merge of a record the owner matched by hand (no action row to revert) with one the run "
                       "matched: the owner's match, and the count of automatic ones.",
                       merge(client, s["x"], s["y"]))

    assert refusal["code"] == "statement_matched" and refusal["detail"]["also_automatic"] == 1
    assert [match["action_id"] for match in refusal["detail"]["matches"]] == [None]


@records("release-preview-409-settlement-line")
def test_release_preview_of_a_group_matched_to_a_settlement_line(client, seed, db_session, run, portfolio_stub,
                                                                 contract):
    s = owner_recorded(client, seed, db_session, run, portfolio_stub)

    refusal = contract("release-preview-409-settlement-line",
                       "The preview of a group matched to a securities settlement line: refused, with the reason.",
                       preview(client, s["group"]))

    assert refusal["code"] == "settlement_matched"
    assert {match["reason"] for match in refusal["detail"]["matches"]} == {"settlement_line"}


@records("merge-409-settlement-dividend-line")
def test_merge_of_a_record_matched_to_a_dividend_line(client, seed, db_session, run, portfolio_stub, contract):
    bank, _ = settlement_bank(seed, db_session)
    portfolio_stub.dividends = [dividend_row(7, "2026-09-13", "990")]
    recorded = seed.entry(bank, "990", kind="income", day=SETTLE_DAY)
    other = seed.entry(bank, "40", kind="income", day=SETTLE_DAY)
    db_session.commit()
    recorded_id, other_id = recorded.id, other.id
    statement_id = submit_bank(db_session, run, bank, [dividend_line(1, SETTLE_DAY, "990")])
    assert [c.entry_id for c in _active(db_session, statement_id)] == [recorded_id]

    refusal = contract("merge-409-settlement-dividend-line",
                       "A merge of a record the run matched to a dividend line of an account with a settlement "
                       "source.",
                       merge(client, recorded_id, other_id))

    assert refusal["code"] == "settlement_matched"
    assert [match["reason"] for match in refusal["detail"]["matches"]] == ["dividend_line"]


@records("merge-409-settlement-dividend-twin")
def test_merge_of_a_record_that_would_read_as_a_booked_dividend(client, db_session, beside_a_dividend, contract):
    s = beside_a_dividend

    refusal = contract("merge-409-settlement-dividend-twin",
                       "A merge of a record whose match keeps it from being taken for a dividend the system booked.",
                       merge(client, s["own"], s["other"]))

    assert refusal["code"] == "settlement_matched"
    assert [match["reason"] for match in refusal["detail"]["matches"]] == ["dividend_twin"]


# --- the folder ------------------------------------------------------------------------------------------------------

def test_the_folder_holds_exactly_the_recorded_scenarios():
    """The index the app's spec reads names every scenario of this module, and the folder holds a file for each and
    no other: a scenario added here without the app's spec knowing fails there, a file nobody produces fails here."""
    assert len(SCENARIOS) == len(set(SCENARIOS))
    _check(INDEX, {"scenarios": sorted(SCENARIOS)})
    held = sorted(path.name[:-len(SUFFIX)] for path in FOLDER.glob(f"*{SUFFIX}"))
    assert held == sorted([*SCENARIOS, INDEX])
