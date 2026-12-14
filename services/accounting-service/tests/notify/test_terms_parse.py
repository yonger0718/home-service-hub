import json
from dataclasses import replace
from pathlib import Path

import pytest

from notify.terms_config import CardEntry
from notify.terms_parse import (CardResult, TermsParseError, TruncatedSource, digest, join_rules,
                                last_json_block, parse_result, source_ok)
from tests.notify import terms_fixtures as fx

ON = "https://www.example-bank.com/cards/terms"
CARDS = (
    CardEntry(account_id=101, official="Card A", bank_domains=("example-bank.com",), tier="precise"),
    CardEntry(account_id=102, official="Card B", bank_domains=("example-bank.com",), tier="signal"),
    CardEntry(account_id=301, official="Card C", bank_domains=("us-example.com",), tier="precise"),
    CardEntry(account_id=103, official="Card D", bank_domains=("example-bank.com",), tier="precise"),
)
ONE = CARDS[:1]


def by_id(result, account_id):
    return next(c for c in result.cards if c.account_id == account_id)


def test_last_json_block_picks_last():
    assert json.loads(last_json_block(fx.TWO_BLOCKS_STDOUT))["cards"][0]["status"] == "unchanged"


def test_no_json_block_raises():
    with pytest.raises(TermsParseError) as ei:
        last_json_block(fx.NO_JSON_STDOUT)
    assert ei.value.archive is None and ei.value.reason == "parse"
    with pytest.raises(TermsParseError):
        parse_result("{not even a block", CARDS)


def test_error_str_reads_archive_at_call_time_and_carries_no_text():
    secret = "SECRET-MODEL-TEXT"
    with pytest.raises(TermsParseError) as ei:
        parse_result("```json\n{\"cards\": \"" + secret + "\"\n```", CARDS)
    exc = ei.value
    assert str(exc) == "parse None" and secret not in repr(exc) and exc.__cause__ is None
    exc.archive = Path("/r/x")
    assert str(exc) == "parse /r/x"


def test_host_rule_normalises_case_and_trailing_dot():
    doms = ("Example-Bank.com.",)
    assert source_ok("HTTPS://Www.Example-Bank.com./terms", doms)
    assert source_ok("https://www.example-bank.com/x", doms)
    assert source_ok("https://example-bank.com", doms)
    assert not source_ok("http://www.example-bank.com/x", doms)
    assert not source_ok("https://user@example-bank.com", doms)
    assert not source_ok("https://user:pw@example-bank.com", doms)
    assert not source_ok("https://evil-example-bank.com", doms)
    assert not source_ok("https://example-bank.com.evil.com/", doms)
    assert not source_ok("https://evil.com/example-bank.com", doms)
    assert not source_ok("https://evil.com/?u=example-bank.com", doms)
    assert not source_ok("https://example-bank.com:8443/x", doms)
    assert source_ok("https://example-bank.com:443/x", doms)
    assert not source_ok("https:///x", doms)
    assert not source_ok("", doms)
    assert not source_ok("https://[::1/x", doms)


def test_off_domain_finding_downgrades_to_unverified():
    r = by_id(parse_result(fx.FULL_STDOUT, CARDS), 101)
    assert r.status == "changed"
    assert [f.rule_id for f in r.findings] == [162]
    assert [f.field for f in r.unverified] == ["missing_rule"]
    assert r.current_period_end.date == "2027-03-31"
    assert r.sources == (ON,)  # off-domain source never survives


def test_next_terms_off_domain_dropped_and_url_kept():
    card = {"account_id": 301, "status": "announced",
            "next_terms": {"announced": True, "period": [None, None], "rules": [],
                           "source": "https://evil.com/n", "quote": "q"}}
    r = by_id(parse_result(fx.one_card(card), CARDS[2:3]), 301)
    assert r.next_terms is None and r.next_terms_unverified_url == "https://evil.com/n"


def test_period_end_off_domain_or_empty_quote_is_null():
    def run(pe):
        return parse_result(fx.one_card({"account_id": 101, "status": "unchanged",
                                         "current_period_end": pe}), ONE).cards[0]
    assert run({"date": "2027-03-31", "source": "https://evil.com/x", "quote": "q"}).current_period_end is None
    assert run({"date": "2027-03-31", "source": ON, "quote": ""}).current_period_end is None
    assert run({"date": "2027-03-31"}).current_period_end is None
    assert run(None).current_period_end is None
    assert run({"date": "2027-03-31", "source": ON, "quote": "q"}).current_period_end.date == "2027-03-31"


def test_empty_quote_finding_is_unverified():
    f = {"rule_id": 1, "field": "rate", "site": "1", "system": "2", "source": ON, "quote": "  "}
    r = parse_result(fx.one_card({"account_id": 101, "status": "changed", "findings": [f]}), ONE).cards[0]
    assert r.findings == () and len(r.unverified) == 1


def test_next_terms_empty_quote_sets_unverified_url():
    card = {"account_id": 301, "status": "announced",
            "next_terms": {"announced": True, "period": [None, None], "rules": [],
                           "source": "https://cards.us-example.com/n", "quote": ""}}
    r = parse_result(fx.one_card(card), CARDS[2:3]).cards[0]
    assert r.next_terms is None and r.next_terms_unverified_url == "https://cards.us-example.com/n"


def test_missing_card_is_not_found_and_foreign_id_fails():
    result = parse_result(fx.FULL_STDOUT, CARDS)
    assert [c.account_id for c in result.cards] == [101, 102, 301, 103]
    miss = by_id(result, 103)
    assert miss.status == "not_found" and miss.findings == () and miss.next_terms is None
    with pytest.raises(TermsParseError):
        parse_result(fx.FOREIGN_ID_STDOUT, CARDS)
    dup = fx.one_card({"account_id": 101, "status": "unchanged"})
    dup = dup.replace('"cards": [', '"cards": [{"account_id": 101, "status": "unchanged"},')
    with pytest.raises(TermsParseError):
        parse_result(dup, ONE)


def test_status_required_fields():
    with pytest.raises(TermsParseError):
        parse_result(fx.one_card({"account_id": 101, "status": "changed"}), ONE)
    with pytest.raises(TermsParseError):
        parse_result(fx.one_card({"account_id": 301, "status": "announced"}), CARDS[2:3])
    with pytest.raises(TermsParseError):
        parse_result(fx.one_card({"account_id": 101, "status": "bogus"}), ONE)
    assert parse_result(fx.one_card({"account_id": 101, "status": "not_found"}), ONE).cards[0].status == "not_found"


def _announced(rate, cap):
    return {"account_id": 301, "status": "announced",
            "next_terms": {"announced": True, "period": ["2027-01-01", None],
                           "rules": [{"name": "R", "rate": rate, "cap": cap, "notes": " a  b "}],
                           "source": "https://cards.us-example.com/n", "quote": "q"}}


def test_numbers_accepted_and_canonicalised():
    r = parse_result(fx.one_card(_announced(3, "3.0000")), CARDS[2:3]).cards[0]
    rule = r.next_terms.rules[0]
    assert rule["rate"] == "3" and rule["cap"] == "3"
    r = parse_result(fx.one_card(_announced("100", None)), CARDS[2:3]).cards[0]
    assert r.next_terms.rules[0]["rate"] == "100" and r.next_terms.rules[0]["cap"] is None
    for bad in (True, [3], {"v": 3}):
        with pytest.raises(TermsParseError):
            parse_result(fx.one_card(_announced(bad, None)), CARDS[2:3])
        with pytest.raises(TermsParseError):
            parse_result(fx.one_card(_announced(3, bad)), CARDS[2:3])


def _rule(rate, cap, notes=" a  b "):
    card = _announced(rate, cap)
    card["next_terms"]["rules"][0]["notes"] = notes
    return parse_result(fx.one_card(card), CARDS[2:3]).cards[0].next_terms.rules[0]


def test_worded_rate_and_cap_move_to_notes():
    """A miles or points card has no percent rate; the model's wording must not fail the whole run."""
    rule = _rule("NT$15=1旅遊積分", None)
    assert rule["rate"] is None and rule["cap"] is None
    assert rule["notes"] == "回饋率 NT$15=1旅遊積分； a  b "
    rule = _rule("3", "每期  888 點", notes=None)
    assert rule["rate"] == "3" and rule["cap"] is None and rule["notes"] == "上限 每期 888 點"
    rule = _rule("abc", "無上限", notes="  ")
    assert rule["rate"] is None and rule["cap"] is None and rule["notes"] == "回饋率 abc；上限 無上限"
    rule = _rule("x" * 200, None, notes=None)
    assert rule["notes"] == "回饋率 " + "x" * 80
    rule = _rule(" ", "", notes="n")  # blank text is no value and no remark
    assert rule["rate"] is None and rule["cap"] is None and rule["notes"] == "n"


def test_percent_sign_on_rate_is_dropped():
    assert _rule("0.88%", None)["rate"] == "0.88" and _rule("3 ％", None)["rate"] == "3"
    assert _rule("1.5 %", None)["notes"] == " a  b "
    rule = _rule(3, "200%", notes=None)  # only a rate is a percent
    assert rule["cap"] is None and rule["notes"] == "上限 200%"


def _prec(quote="same quote", rate=3, order=False):
    fs = [{"rule_id": 1, "field": "rate", "site": "3", "system": "2", "source": ON, "quote": quote},
          {"rule_id": 2, "field": "cap", "site": "9", "system": "8", "source": ON, "quote": "q2"}]
    if order:
        fs.reverse()
    card = {"account_id": 101, "status": "changed", "findings": fs,
            "next_terms": {"announced": True, "period": [None, None],
                           "rules": [{"name": "R", "rate": rate, "cap": None, "notes": None}],
                           "source": ON, "quote": "nq"}}
    return parse_result(fx.one_card(card), ONE).cards[0]


def test_digest_stable_under_number_form_and_whitespace():
    base = digest(_prec(), "precise")
    assert len(base) == 64
    assert digest(_prec(quote="  same \n quote\t"), "precise") == base
    assert digest(_prec(rate="3.0000"), "precise") == base
    assert digest(_prec(order=True), "precise") == base
    assert digest(_prec(rate=4), "precise") != base
    assert digest(_prec(quote="other quote"), "precise") != base


def test_signal_digest_hashes_notes_only():
    def sig(notes, status="signal"):
        return parse_result(fx.one_card({"account_id": 102, "status": status, "notes": notes}),
                            CARDS[1:2]).cards[0]
    assert digest(sig("a  b"), "signal") == digest(sig(" a b\n"), "signal")
    assert digest(sig("a b"), "signal") != digest(sig("a c"), "signal")
    assert digest(sig("a b", "unchanged"), "signal") == digest(sig("a b"), "signal")


def test_truncated_entries_attached_to_card():
    r = parse_result(fx.FULL_STDOUT, CARDS)
    assert by_id(r, 101).truncated == (TruncatedSource(ON, True, "first ~40k chars of ~130k"),)
    assert by_id(r, 102).truncated == ()
    assert isinstance(r.fetch_log, dict) and r.fetch_log["tool_calls"] == 15
    assert isinstance(by_id(r, 101), CardResult)


HOSTILE = [
    "https://evil.com\\.example-bank.com/",
    "https://evil.com%2f.example-bank.com/",
    "https://evil.com\x00.example-bank.com/",
    "https://exam\tple-bank.com/",
    "https://example-bank.com/x https://evil.com",
    "https://example-bank.com/x\nhttps://evil.com",
    "https://.example-bank.com/",
    "https://example-bank.com/" + "a" * 2100,
]


@pytest.mark.parametrize("url", HOSTILE)
def test_source_rule_rejects_hostile_urls(url):
    assert not source_ok(url, ("example-bank.com",))


def test_source_rule_accepts_good_urls():
    d = ("example-bank.com",)
    assert source_ok("https://www.example-bank.com/x", d)
    assert source_ok("HTTPS://Www.Example-Bank.com./terms", d)
    assert source_ok("https://EXAMPLE-BANK.COM:443/x", d)


def test_deeply_nested_json_is_parse_error():
    text = "```json\n" + "[" * 100000 + "\n```"
    with pytest.raises(TermsParseError):
        parse_result(text, ONE)


def test_decimal_bounds():
    def rate(v):
        return parse_result(fx.one_card(_announced(v, None)), CARDS[2:3]).cards[0].next_terms.rules[0]["rate"]
    assert rate("1E+1") == "10" and rate("-0") == "0"
    for bad in ("1e50000000", "1" * 41, "1e31", "1e31%", float("nan"), float("inf")):
        with pytest.raises(TermsParseError):
            rate(bad)
    assert rate("NaN") is None  # words, not a number: kept as a remark


def test_unverified_finding_source_is_sanitised():
    def run(src):
        f = {"rule_id": 1, "field": "rate", "site": "1", "system": "2", "source": src, "quote": "q"}
        return parse_result(fx.one_card({"account_id": 101, "status": "changed", "findings": [f]}),
                            ONE).cards[0].unverified[0].source
    assert run("https://evil.com/p") == "https://evil.com/p"
    assert run("https://evil.com/p x\nhttps://a") == ""
    assert run("https://evil.com\\x") == ""


def test_fetch_log_sanitised():
    log = {"tool_calls": 3,
           "failed": [ON + " (403)", "https://evil.com/x (403)", "junk url"],
           "truncated": [{"account_id": 101, "url": "https://us-example.com/x", "read": "r1"},
                         {"account_id": 101, "url": ON, "read": "r2"}]}
    r = parse_result(fx.one_card({"account_id": 101, "status": "unchanged"}, fetch_log=log), ONE)
    assert r.fetch_log["tool_calls"] == 3
    assert r.fetch_log["failed"] == [ON + " (403)"]  # failing entries are dropped (final fix A1)
    assert r.cards[0].truncated == (TruncatedSource("https://us-example.com/x", False, "r1"),
                                    TruncatedSource(ON, True, "r2"))
    assert [e["url"] for e in r.fetch_log["truncated"]] == ["[unverified source]", ON]
    bad = fx.one_card({"account_id": 101, "status": "unchanged"}, fetch_log={"tool_calls": "3"})
    with pytest.raises(TermsParseError):
        parse_result(bad, ONE)


def test_iso_date_normalised_and_period_end_type_errors():
    nt = _announced(1, None)
    nt["next_terms"]["period"] = ["20270331", None]
    assert parse_result(fx.one_card(nt), CARDS[2:3]).cards[0].next_terms.period == ("2027-03-31", None)
    pe = {"date": "2027-03-31", "source": 5, "quote": "q"}
    with pytest.raises(TermsParseError):
        parse_result(fx.one_card({"account_id": 101, "status": "unchanged", "current_period_end": pe}), ONE)


def test_digest_covers_unverified_and_unverified_url():
    base = _prec()
    assert digest(replace(base, next_terms_unverified_url="https://evil.com/a"), "precise") != digest(base, "precise")
    assert digest(replace(base, next_terms_unverified_url="  "), "precise") == digest(base, "precise")
    extra = replace(base, unverified=base.unverified + (replace(base.findings[0], source="https://evil.com"),))
    assert digest(extra, "precise") != digest(base, "precise")


def test_unverified_url_filtered_and_blank_is_none():
    def run(src):
        card = _announced(1, None)
        card["next_terms"]["source"] = src
        card["next_terms"]["quote"] = ""
        return parse_result(fx.one_card(card), CARDS[2:3]).cards[0].next_terms_unverified_url
    assert run("https://evil.com/a") == "https://evil.com/a"
    assert run("https://evil.com/a b") is None
    assert run("   ") is None


@pytest.mark.parametrize("suffix", [" (403) https://evil.com", " https://evil.com", " <https://evil.com>",
                                    " (see evil.com/x)"])
def test_failed_entry_hostile_suffix_dropped(suffix):
    log = {"failed": [ON + suffix, ON + " (403)", ON + " (timeout)"]}
    r = parse_result(fx.one_card({"account_id": 101, "status": "unchanged"}, fetch_log=log), ONE)
    assert r.fetch_log["failed"] == [ON, ON + " (403)", ON + " (timeout)"]


def test_truncated_read_whitelisted_and_log_keys_dropped():
    def run(read):
        log = {"note": "https://evil.com",
               "truncated": [{"account_id": 101, "url": ON, "read": read}]}
        r = parse_result(fx.one_card({"account_id": 101, "status": "unchanged"}, fetch_log=log), ONE)
        assert "note" not in r.fetch_log
        return r.fetch_log["truncated"][0]["read"], r.cards[0].truncated[0]
    assert run("x https://evil.com y") == ("", TruncatedSource(ON, True, ""))
    assert run("first ~40k chars of ~130k") == ("first ~40k chars of ~130k",
                                                TruncatedSource(ON, True, "first ~40k chars of ~130k"))
    assert run("前 4 萬字")[0] == "前 4 萬字"


@pytest.mark.parametrize("bad", ["1_0", "\u0661\u0662", "1 0", "0x10"])
def test_numeric_strings_ascii_only(bad):
    """Python's lenient numerals are never read as a number: the text is a remark."""
    for rate, cap in ((bad, None), (3, bad)):
        rule = parse_result(fx.one_card(_announced(rate, cap)), CARDS[2:3]).cards[0].next_terms.rules[0]
        assert (rule["rate"], rule["cap"]) == ((None, None) if rate == bad else ("3", None))
        assert bad in rule["notes"]


# --- C1: printable-URL rule (final fix A1) ---------------------------------------------------------------------

SMUGGLE = ["#<https://evil.example/x>", "/<@&1>", "/@everyone", "/a`b`", "/a*b*", "/[x](y)", "/a'b", "/a\"b",
           "/a{b}", "/a|b", "/a^b", "/a[b]"]


@pytest.mark.parametrize("tail", SMUGGLE)
def test_source_rule_rejects_unprintable_url_chars(tail):
    assert not source_ok(ON + tail, ("example-bank.com",))


def test_source_rule_accepts_rfc3986_printables():
    assert source_ok(ON + "/a-b._~:/?q=1&r=(2)!$+,;%20#frag", ("example-bank.com",))


@pytest.mark.parametrize("tail", SMUGGLE)
def test_smuggled_finding_source_is_unverified(tail):
    f = {"rule_id": 1, "field": "rate", "site": "1", "system": "2", "source": ON + tail, "quote": "q"}
    r = parse_result(fx.one_card({"account_id": 101, "status": "changed", "findings": [f],
                                  "sources": [ON + tail]}), ONE).cards[0]
    assert r.findings == () and len(r.unverified) == 1 and r.sources == ()


@pytest.mark.parametrize("tail", SMUGGLE)
def test_smuggled_truncated_url_keeps_flag_unverified(tail):
    log = {"truncated": [{"account_id": 101, "url": ON + tail, "read": "r1"}]}
    r = parse_result(fx.one_card({"account_id": 101, "status": "unchanged"}, fetch_log=log), ONE)
    (t,) = r.cards[0].truncated
    assert t.verified is False and t.read == "r1"
    assert r.fetch_log["truncated"][0]["url"] == "[unverified source]"


@pytest.mark.parametrize("tail", SMUGGLE)
def test_smuggled_failed_url_dropped(tail):
    log = {"failed": [ON + tail + " (403)", ON + " (500)"]}
    r = parse_result(fx.one_card({"account_id": 101, "status": "unchanged"}, fetch_log=log), ONE)
    assert r.fetch_log["failed"] == [ON + " (500)"]


# --- I2: findings joined to the frozen input (final fix A3) ------------------------------------------------------

ROWS = {101: ({"id": 1, "name": "R1", "rate": "3", "ends_on": None, "total_cap": "200"},)}


def _joined(*findings, rows=ROWS):
    card = {"account_id": 101, "status": "changed", "findings": list(findings)}
    return join_rules(parse_result(fx.one_card(card), ONE), rows).cards[0]


def _f(rule_id=1, field="rate", site="4", system="2"):
    return {"rule_id": rule_id, "field": field, "site": site, "system": system, "source": ON, "quote": "q"}


def test_join_unknown_rule_id_is_unverified():
    r = _joined(_f(rule_id=99))
    assert r.findings == () and [(u.rule_id, u.reason) for u in r.unverified] == [(99, "未知規則")]


def test_join_null_rule_id_needs_missing_rule_field():
    r = _joined(_f(rule_id=None, field="rate"), _f(rule_id=None, field="missing_rule", site="new", system="x"))
    assert [f.field for f in r.findings] == ["missing_rule"] and r.findings[0].system is None
    assert [(u.field, u.reason) for u in r.unverified] == [("rate", "未知規則")]


def test_join_system_value_comes_from_input_rule():
    r = _joined(_f(system="999"), _f(field="ends_on", site="2027-03-31", system="2026-01-01"),
                _f(field="cap", system="7"))
    assert [(f.field, f.system) for f in r.findings] == [("rate", "3"), ("ends_on", None), ("cap", None)]
    assert digest(_joined(_f(system="999")), "precise") == digest(_joined(_f(system="1")), "precise")


def test_join_keeps_unverified_and_other_fields():
    off = dict(_f(), source="https://evil.com/x")
    r = _joined(off, _f())
    assert [u.reason for u in r.unverified] == [""] and r.findings[0].site == "4" and r.status == "changed"


# --- final fix A4 / A5 / B2 ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("aid", [[101], {"a": 1}, True, "101", None, 101.0])
def test_truncated_account_id_must_be_int(aid):
    log = {"truncated": [{"account_id": aid, "url": ON, "read": "r"}, {"account_id": 101, "url": ON, "read": "k"}]}
    r = parse_result(fx.one_card({"account_id": 101, "status": "unchanged"}, fetch_log=log), ONE)
    assert r.cards[0].truncated == (TruncatedSource(ON, True, "k"),)
    assert [e["read"] for e in r.fetch_log["truncated"]] == ["k"]


def test_next_terms_unverified_url_only_when_announced():
    def run(announced):
        card = _announced(1, None)
        card["next_terms"].update(announced=announced, source="https://evil.com/a")
        card["status"] = "announced" if announced else "unchanged"
        return parse_result(fx.one_card(card), CARDS[2:3]).cards[0]
    assert run(True).next_terms_unverified_url == "https://evil.com/a"
    r = run(False)
    assert r.next_terms_unverified_url is None and r.next_terms is None


def _read(value):
    log = {"truncated": [{"account_id": 101, "url": ON, "read": value}]}
    return parse_result(fx.one_card({"account_id": 101, "status": "unchanged"}, fetch_log=log), ONE).cards[0].truncated[0].read


def test_read_text_length_and_anchoring():
    assert _read("a" * 80) == "a" * 80
    assert _read("a" * 81) == ""
    assert _read("first 40k\n") == "" and _read("first 40k\n\n") == ""
    assert _read("١٢k") == "" and _read("４０k") == ""  # Arabic-Indic / fullwidth digits
    assert _read("前 4 萬字") == "前 4 萬字"


@pytest.mark.parametrize("suffix,kept", [(" (\u0664\u0660\u0663)", ""), (" (" + "a" * 41 + ")", ""),
                                         (" (403)\n", " (403)"), (" (403)\n(x)", ""), (" (a\nb)", "")])
def test_failed_suffix_fullmatch_ascii(suffix, kept):
    log = {"failed": [ON + suffix]}
    r = parse_result(fx.one_card({"account_id": 101, "status": "unchanged"}, fetch_log=log), ONE)
    assert r.fetch_log["failed"] == [ON + kept]  # the entry is stripped first; a trailing newline is whitespace


def test_source_ok_rejects_discord_substring():
    doms = ("example-bank.com",)
    assert not source_ok("https://www.example-bank.com/x/discord.gg/abc", doms)
    assert not source_ok("https://www.example-bank.com/x/DiscordApp.com/invite/abc", doms)


def test_discord_failed_dropped_truncated_unverified():
    bad = ON + "/x/discord.gg/abc"
    log = {"failed": [bad + " (403)", ON + " (500)"], "truncated": [{"account_id": 101, "url": bad, "read": "r1"}]}
    r = parse_result(fx.one_card({"account_id": 101, "status": "unchanged"}, fetch_log=log), ONE)
    assert r.fetch_log["failed"] == [ON + " (500)"]
    (t,) = r.cards[0].truncated
    assert t.verified is False and t.read == "r1"
    assert r.fetch_log["truncated"][0]["url"] == "[unverified source]"


def test_digest_ignores_period_end_source_and_quote():
    """The model quotes another sentence (or URL form) of the same page on most runs; only a moved date is news."""
    def card(day="2026-12-31", source=ON, quote="valid until 2026-12-31"):
        raw = {"account_id": 101, "status": "unchanged",
               "current_period_end": {"date": day, "source": source, "quote": quote}}
        return parse_result(fx.one_card(raw), ONE).cards[0]

    base = digest(card(), "precise")
    assert digest(card(quote="the programme ends on 31 December 2026"), "precise") == base
    assert digest(card(source=ON + "?lang=zh"), "precise") == base
    assert digest(card(day="2027-03-31"), "precise") != base
    assert digest(replace(card(), current_period_end=None), "precise") != base


# --- #286: failed fetches belong to the card that asked for them ---

_A = CardEntry(account_id=101, official="A", bank_domains=("example-bank.com",), tier="precise")
_B = CardEntry(account_id=102, official="B", bank_domains=("example-bank.com",), tier="precise")
_C = CardEntry(account_id=301, official="C", bank_domains=("us-example.com",), tier="precise")
_UA, _UB = "https://www.example-bank.com/a", "https://www.example-bank.com/b"


def _two(failed, cards=(_A, _B)):
    payload = {"cards": [{"account_id": c.account_id, "status": "unchanged"} for c in cards],
               "fetch_log": {"tool_calls": 1, "failed": failed, "truncated": []}}
    r = parse_result(fx._wrap(payload), cards)
    return r, {c.account_id: c.failed for c in r.cards}


def test_failed_object_goes_to_the_card_it_names():
    r, by = _two([{"account_id": 101, "url": _UA, "status": "403"}, {"account_id": 102, "url": _UB, "status": 500},
                  {"account_id": 102, "url": " " + _UA + " "}])
    assert by == {101: (_UA + " (403)",), 102: (_UB + " (500)", _UA)}
    assert r.fetch_log["failed"] == [_UA + " (403)", _UB + " (500)", _UA]


@pytest.mark.parametrize("entry", [
    {"account_id": 101, "url": "https://evil.com/x", "status": "403"},  # off the named card's domains
    {"account_id": 301, "url": _UA, "status": "403"},                    # another card's bank
    {"account_id": 999, "url": _UA}, {"account_id": "101", "url": _UA}, {"account_id": True, "url": _UA},
    {"account_id": None, "url": _UA}, {"url": _UA}, {"account_id": 101, "url": None}, {"account_id": 101},
    {"account_id": 101, "url": _UA + "/<@&1>"}, 42, None, ["x"],
])
def test_failed_object_that_cannot_be_attributed_is_dropped(entry):
    r, by = _two([entry], cards=(_A, _B, _C))
    assert by == {101: (), 102: (), 301: ()} and r.fetch_log["failed"] == []


@pytest.mark.parametrize("status, shown", [("403", " (403)"), ("read_timeout", " (read_timeout)"), (404, " (404)"),
                                            ("", ""), (None, ""), ("<@&1>", ""), ("x" * 41, ""), ("a\nb", ""),
                                            (True, ""), (["403"], ""), (4.5, "")])
def test_failed_object_status_is_kept_only_when_plain(status, shown):
    _, by = _two([{"account_id": 101, "url": _UA, "status": status}])
    assert by[101] == (_UA + shown,)


def test_failed_string_with_one_owner_is_attributed():
    r, by = _two(["https://www.us-example.com/t (403)", _UA + " (500)"], cards=(_A, _C))
    assert by == {101: (_UA + " (500)",), 301: ("https://www.us-example.com/t (403)",)}


def test_failed_string_on_a_shared_domain_is_shown_under_no_card():
    r, by = _two([_UA + " (403)"])
    assert by == {101: (), 102: ()}
    assert r.fetch_log["failed"] == [_UA + " (403)"]  # still in the archived log


def test_a_card_missing_from_the_answer_keeps_its_failed_fetches():
    payload = {"cards": [], "fetch_log": {"failed": [{"account_id": 101, "url": _UA, "status": "403"}]}}
    (c,) = parse_result(fx._wrap(payload), (_A,)).cards
    assert c.status == "not_found" and c.failed == (_UA + " (403)",)


# --- #286: the unverified digest, and why a finding was demoted ---

def _dcard(**kw):
    base = dict(account_id=101, status="changed", current_period_end=None, findings=(), unverified=(),
                next_terms=None, next_terms_unverified_url=None, sources=(), notes="", truncated=())
    return CardResult(**{**base, **kw})


def test_unverified_digest_ignores_the_models_system_claim():
    from notify.terms_parse import Finding
    def f(system):
        return Finding(162, "rate", "9", system, "https://evil.com/p", "q")
    assert digest(_dcard(unverified=(f("3"),)), "precise") == digest(_dcard(unverified=(f("3.5"),)), "precise")
    assert digest(_dcard(unverified=(f("3"),)), "precise") != digest(
        _dcard(unverified=(replace(f("3"), site="10"),)), "precise")
    # a verified finding's system side is the joined rule value: its change is news
    assert digest(_dcard(findings=(f("3"),)), "precise") != digest(_dcard(findings=(f("3.5"),)), "precise")


@pytest.mark.parametrize("source, quote, reason", [
    (ON, "", "無引文"), (ON, "  \n", "無引文"), ("https://evil.com/p", "", ""), ("https://evil.com/p", "q", ""),
])
def test_demotion_names_the_real_reason(source, quote, reason):
    f = {"rule_id": 1, "field": "rate", "site": "1", "system": "2", "source": source, "quote": quote}
    (u,) = parse_result(fx.one_card({"account_id": 101, "status": "changed", "findings": [f]}), ONE).cards[0].unverified
    assert u.reason == reason


def test_text_that_cannot_be_encoded_is_a_parse_error():
    """A lone surrogate escape is valid JSON but cannot be written or sent: refuse the answer, no traceback."""
    raw = '{"cards": [{"account_id": 101, "status": "signal", "notes": "\\ud83d"}], "fetch_log": {}}'
    with pytest.raises(TermsParseError):
        parse_result("```json\n" + raw + "\n```\n", ONE)


def test_boolean_finding_value_is_read_as_true_or_false():
    # is_basic is a boolean rule field: the model answers it with a JSON boolean (run 20261207T010002Z)
    rows = {101: ({"id": 1, "is_basic": True},)}
    r = _joined(_f(field="is_basic", site=False, system=True), rows=rows)
    assert [(f.field, f.site, f.system) for f in r.findings] == [("is_basic", "false", "true")]
    assert _joined(_f(field="is_basic", site=True, system=False), rows=rows).findings[0].site == "true"
