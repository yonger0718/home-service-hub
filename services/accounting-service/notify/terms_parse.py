"""Hermes terms verdict: last fenced JSON block, strict validation, source rule, per-card digest."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from notify.config import PRINTABLE_URL as _PRINTABLE
from notify.terms_config import CardEntry

STATUSES = ("unchanged", "changed", "announced", "not_found", "signal")
_BLOCK = re.compile(r"```json[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)
_NOTES_MAX = 500


class TermsParseError(Exception):
    """Unusable Hermes answer; never carries model text. The CLI sets ``archive`` before re-raising."""

    reason = "parse"

    def __init__(self, archive: Path | None = None):
        super().__init__()
        self.archive = archive

    def __str__(self) -> str:
        return f"{self.reason} {self.archive}"


@dataclass(frozen=True)
class Finding:
    rule_id: int | None
    field: str
    site: str | None
    system: str | None
    source: str
    quote: str
    reason: str = ""  # why an unverified item is unverified; "" = source rule


UNKNOWN_RULE = "未知規則"
NO_QUOTE = "無引文"  # the source passes the source rule but the finding quotes nothing from it


@dataclass(frozen=True)
class PeriodEnd:
    date: str
    source: str
    quote: str


@dataclass(frozen=True)
class NextTerms:
    announced: bool
    period: tuple[str | None, str | None]
    rules: tuple[dict, ...]
    source: str | None
    quote: str | None


@dataclass(frozen=True)
class TruncatedSource:
    """A ``fetch_log.truncated`` entry for one card. ``url`` is the verified URL, or (``verified`` False) the
    cleaned raw text whose host alone may be printed."""

    url: str
    verified: bool
    read: str


@dataclass(frozen=True)
class CardResult:
    account_id: int
    status: str
    current_period_end: PeriodEnd | None
    findings: tuple[Finding, ...]
    unverified: tuple[Finding, ...]
    next_terms: NextTerms | None
    next_terms_unverified_url: str | None
    sources: tuple[str, ...]
    notes: str
    truncated: tuple[TruncatedSource, ...]
    failed: tuple[str, ...] = ()  # this card's failed fetches: "url" or "url (status)", the URL through source_ok


@dataclass(frozen=True)
class TermsResult:
    cards: tuple[CardResult, ...]
    fetch_log: dict


def last_json_block(text: str) -> str:
    blocks = _BLOCK.findall(text)
    if not blocks:
        raise TermsParseError()
    return blocks[-1]


def _norm_domain(d: str) -> str:
    d = d.strip().lower()
    return d[:-1] if d.endswith(".") else d


_BAD_CHARS = re.compile(r"[\s\x00-\x1f\x7f\\]")
_DISCORD = re.compile(r"discord", re.IGNORECASE)  # invite hosts Discord renders without a scheme; no bank URL has it
_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_URL_MAX = 2048


def _clean_url(url: str) -> bool:
    return len(url) <= _URL_MAX and not _BAD_CHARS.search(url)


def _safe_url(value: str) -> str:
    value = value.strip()
    return value if _clean_url(value) else ""


def source_ok(url: str, domains: tuple[str, ...]) -> bool:
    """https, printable URL characters only, no userinfo, no ``discord`` substring, no non-443 port, valid labels, host equal to / under a
    bank domain. Every URL the message prints in full passes this."""
    if not isinstance(url, str):
        return False
    url = url.strip()
    if not _clean_url(url) or not _PRINTABLE.fullmatch(url) or _DISCORD.search(url):
        return False
    try:
        parts = urlsplit(url)
        if "%" in parts.netloc:
            return False
        scheme, user, pw = parts.scheme.lower(), parts.username, parts.password
        host, port = parts.hostname, parts.port
    except (ValueError, AttributeError):
        return False
    if scheme != "https" or user is not None or pw is not None or not host:
        return False
    if port not in (None, 443):
        return False
    host = _norm_domain(host)
    if not host or not all(_LABEL.match(lb) for lb in host.split(".")):
        return False
    for d in map(_norm_domain, domains):
        if d and (host == d or host.endswith("." + d)):
            return True
    return False


def _bad() -> TermsParseError:
    return TermsParseError()


_NUM = re.compile(r"^-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?$")


def _dec(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise _bad()
    text = str(value).strip()
    if len(text) > 40 or (isinstance(value, str) and not _NUM.match(text)):
        raise _bad()
    try:
        d = Decimal(text)
        if not d.is_finite() or abs(d.adjusted()) > 30:
            raise _bad()
        out = "{:f}".format(d.normalize())
    except (ArithmeticError, ValueError):
        raise _bad() from None
    return "0" if out in ("-0", "0") else out


_PERCENT_SIGN = re.compile(r"\s*[%％]$")
_WORDS_MAX = 80
RATE_WORDS, CAP_WORDS = "回饋率", "上限"  # label of a worded value in the row's notes


def _number_or_words(value: object, *, percent: bool = False) -> tuple[str | None, str]:
    """A ``next_terms`` row's ``rate`` / ``cap``: (number, "") or, for text that is not a number, (None, the text
    on one line, at most ``_WORDS_MAX`` characters).

    A miles or points card has no percent rate, and the model then writes the earn ratio as words ("NT$15=1 point").
    The words are a remark, not a reason to refuse the run. A trailing percent sign on a rate is dropped. Text that
    is a number but out of bounds, and a value of any other type, is still refused."""
    if not isinstance(value, str):
        return _dec(value), ""
    text = " ".join(value.split())
    number = _PERCENT_SIGN.sub("", text) if percent else text
    if _NUM.match(number):
        return _dec(number), ""
    return None, text[:_WORDS_MAX]


def _row(raw: dict) -> dict:
    rate, rate_words = _number_or_words(raw.get("rate"), percent=True)
    cap, cap_words = _number_or_words(raw.get("cap"))
    notes = _opt_str(raw.get("notes"))
    words = [f"{label} {w}" for label, w in ((RATE_WORDS, rate_words), (CAP_WORDS, cap_words)) if w]
    if words:
        notes = "；".join(words + ([notes] if notes and notes.strip() else []))
    return {"name": _text(raw.get("name")), "rate": rate, "cap": cap, "notes": notes}


def _iso(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _bad()
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise _bad() from None


def _opt_str(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise _bad()
    return str(value)


def _side(value: object) -> str | None:
    """One side of a finding. A boolean rule field (``is_basic``) is answered with a JSON boolean; it reads as the
    ``true`` / ``false`` text the system side and the dismiss pins use."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return _opt_str(value)


def _text(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _bad()
    return value


def _finding(raw: object) -> Finding:
    if not isinstance(raw, dict):
        raise _bad()
    rid = raw.get("rule_id")
    if rid is not None and (isinstance(rid, bool) or not isinstance(rid, int)):
        raise _bad()
    field = _text(raw.get("field")).strip()
    if not field:
        raise _bad()
    return Finding(rid, field, _side(raw.get("site")), _side(raw.get("system")),
                   _text(raw.get("source")).strip(), _text(raw.get("quote")))


def _demote(f: Finding, reason: str = "") -> Finding:
    return Finding(f.rule_id, f.field, f.site, f.system, _safe_url(f.source), f.quote, reason)


def _period_end(raw: object, domains: tuple[str, ...]) -> PeriodEnd | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise _bad()
    d, src, quote = raw.get("date"), raw.get("source"), raw.get("quote")
    if any(v is not None and not isinstance(v, str) for v in (d, src, quote)):
        raise _bad()
    if not (d and src and quote):
        return None
    if not quote.strip() or not source_ok(src, domains):
        return None
    return PeriodEnd(_iso(d) or "", src.strip(), quote)


def _next_terms(raw: object, domains: tuple[str, ...]) -> tuple[NextTerms | None, str | None]:
    if not isinstance(raw, dict):
        raise _bad()
    announced = raw.get("announced")
    if not isinstance(announced, bool):
        raise _bad()
    period = raw.get("period", [None, None])
    if not isinstance(period, list) or len(period) != 2:
        raise _bad()
    rules_raw = raw.get("rules", [])
    if not isinstance(rules_raw, list):
        raise _bad()
    rules = []
    for r in rules_raw:
        if not isinstance(r, dict):
            raise _bad()
        rules.append(_row(r))
    src, quote = raw.get("source"), raw.get("quote")
    if src is not None and not isinstance(src, str):
        raise _bad()
    if quote is not None and not isinstance(quote, str):
        raise _bad()
    nt = NextTerms(announced, (_iso(period[0]), _iso(period[1])), tuple(rules),
                   src.strip() if src else None, quote)
    if src and quote and quote.strip() and source_ok(src, domains):
        return nt, None
    return None, (_safe_url(src) or None if src and announced else None)  # an unannounced block shows nothing


_UNVERIFIED = "[unverified source]"
_STATUS = r"[0-9]{3}|[A-Za-z0-9 _-]{1,40}"  # ASCII digits only
_FAILED_SUFFIX = re.compile(rf" ?\(({_STATUS})\)")  # fullmatch
_FAILED_STATUS = re.compile(_STATUS)  # fullmatch
_READ = re.compile(r"(?:[^\W\d]|[0-9 ~%,+\-]){0,80}")  # fullmatch; letters of any script, ASCII digits only


def _read_text(value: object) -> str:
    return value if isinstance(value, str) and _READ.fullmatch(value) else ""


def _failed_entry(entry: object, by_id: dict[int, tuple[str, ...]], allowed: tuple[str, ...]) -> tuple[str, list[int]]:
    """(printable text, owning cards) of one ``fetch_log.failed`` entry; ("", []) when it is dropped.

    An object names its card: the URL must pass that card's source rule. A string (the form before #286) is
    attributed by domain only when exactly one card of the run owns it; on a shared domain it belongs to none."""
    if isinstance(entry, dict):
        aid, url, status = entry.get("account_id"), entry.get("url"), entry.get("status")
        if isinstance(aid, bool) or not isinstance(aid, int) or aid not in by_id or not isinstance(url, str):
            return "", []
        url = url.strip()
        if not source_ok(url, by_id[aid]):
            return "", []
        if isinstance(status, int) and not isinstance(status, bool):
            status = str(status)
        ok = isinstance(status, str) and _FAILED_STATUS.fullmatch(status)
        return (f"{url} ({status})" if ok else url), [aid]
    text = _clean_failed(entry, allowed)
    if not text:
        return "", []
    owners = [aid for aid, doms in by_id.items() if source_ok(text.split(" ", 1)[0], doms)]
    return text, owners if len(owners) == 1 else []


def _clean_log(log: dict, cards: tuple[CardEntry, ...]) -> tuple[
        dict, dict[int, tuple[TruncatedSource, ...]], dict[int, tuple[str, ...]]]:
    """The archived log (allowlisted keys, failing URLs replaced or dropped), each card's truncated sources and
    each card's failed fetches."""
    allowed = tuple(d for c in cards for d in c.bank_domains)
    by_id = {c.account_id: c.bank_domains for c in cards}
    out = {k: v for k, v in log.items() if k in ("tool_calls", "failed", "truncated")}
    calls = log.get("tool_calls")
    if calls is not None and (isinstance(calls, bool) or not isinstance(calls, int)):
        raise _bad()
    failed = log.get("failed", [])
    if not isinstance(failed, list):
        raise _bad()
    out["failed"], failed_by = [], {}
    for x in failed:
        text, owners = _failed_entry(x, by_id, allowed)
        if text:
            out["failed"].append(text)
            for aid in owners:
                failed_by.setdefault(aid, []).append(text)
    trunc = log.get("truncated", [])
    if not isinstance(trunc, list):
        raise _bad()
    clean, per_card = [], {}
    for e in trunc:
        if not isinstance(e, dict):
            raise _bad()
        aid, url = e.get("account_id"), e.get("url")
        if isinstance(aid, bool) or not isinstance(aid, int):
            continue  # unattributable entry: dropped
        ok = aid in by_id and source_ok(url, by_id[aid])
        read = _read_text(e.get("read"))
        clean.append({"account_id": aid if aid in by_id else None,
                      "url": url.strip() if ok else _UNVERIFIED, "read": read})
        if aid in by_id:
            shown = url.strip() if ok else (_safe_url(url) if isinstance(url, str) else "")
            per_card.setdefault(aid, []).append(TruncatedSource(shown, ok, read))
    out["truncated"] = clean
    return out, {k: tuple(v) for k, v in per_card.items()}, {k: tuple(v) for k, v in failed_by.items()}


def _clean_failed(entry: object, allowed: tuple[str, ...]) -> str:
    """The entry when its URL passes the source rule (suffix kept only when allowlisted), else "" (dropped)."""
    if not isinstance(entry, str):
        return ""
    url = entry.strip().split(" ", 1)[0]  # "https://... (403)"
    rest = entry.strip()[len(url):]
    if not source_ok(url, allowed):
        return ""
    return url + rest if _FAILED_SUFFIX.fullmatch(rest) else url


def _card(raw: object, entry: CardEntry, trunc: tuple[TruncatedSource, ...],
          failed: tuple[str, ...] = ()) -> CardResult:
    if not isinstance(raw, dict):
        raise _bad()
    status = raw.get("status")
    if status not in STATUSES:
        raise _bad()
    doms = entry.bank_domains
    if status == "changed" and not isinstance(raw.get("findings"), list):
        raise _bad()
    if status == "announced" and not isinstance(raw.get("next_terms"), dict):
        raise _bad()
    fl = raw.get("findings") or []
    if not isinstance(fl, list):
        raise _bad()
    ok, bad = [], []
    for f in map(_finding, fl):
        on_domain = source_ok(f.source, doms)
        if f.quote.strip() and on_domain:
            ok.append(f)
        else:
            bad.append(_demote(f, NO_QUOTE if on_domain else ""))
    nt, nt_url = (None, None)
    if raw.get("next_terms") is not None:
        nt, nt_url = _next_terms(raw["next_terms"], doms)
    srcs = raw.get("sources") or []
    if not isinstance(srcs, list):
        raise _bad()
    notes = raw.get("notes")
    notes = notes[:_NOTES_MAX] if isinstance(notes, str) else ""
    return CardResult(entry.account_id, status, _period_end(raw.get("current_period_end"), doms),
                      tuple(ok), tuple(bad), nt, nt_url,
                      tuple(s.strip() for s in srcs if isinstance(s, str) and source_ok(s, doms)),
                      notes, trunc, failed)


def _empty(entry: CardEntry, trunc: tuple[TruncatedSource, ...], failed: tuple[str, ...] = ()) -> CardResult:
    return CardResult(entry.account_id, "not_found", None, (), (), None, None, (), "", trunc, failed)


def parse_result(stdout: str, cards: tuple[CardEntry, ...]) -> TermsResult:
    block = last_json_block(stdout)
    try:
        data = json.loads(block)
    except (ValueError, RecursionError):
        data = None  # raised below, outside the except: no chained model text
    if not isinstance(data, dict) or not isinstance(data.get("cards"), list):
        raise _bad()
    try:  # a lone surrogate escape is valid JSON, but the text can be neither archived nor sent
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        data = None
    if data is None:
        raise _bad()
    log = data.get("fetch_log")
    log, trunc, failed = _clean_log(log if isinstance(log, dict) else {}, cards)
    entries = {c.account_id: c for c in cards}
    seen: dict[int, object] = {}
    for raw in data["cards"]:
        aid = raw.get("account_id") if isinstance(raw, dict) else None
        if isinstance(aid, bool) or not isinstance(aid, int) or aid not in entries or aid in seen:
            raise _bad()
        seen[aid] = raw
    return TermsResult(tuple(
        _card(seen[c.account_id], c, trunc.get(c.account_id, ()), failed.get(c.account_id, ()))
        if c.account_id in seen else _empty(c, trunc.get(c.account_id, ()), failed.get(c.account_id, ()))
        for c in cards), log)


def _system_value(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _join_card(card: CardResult, rules: tuple[dict, ...]) -> CardResult:
    rows = {r.get("id"): r for r in rules}
    ok, bad = [], list(card.unverified)
    for f in card.findings:
        if (f.rule_id is not None and f.rule_id not in rows) or (f.rule_id is None and f.field != "missing_rule"):
            bad.append(replace(f, reason=UNKNOWN_RULE))
            continue
        row = rows.get(f.rule_id, {})
        ok.append(replace(f, system=_system_value(row[f.field]) if f.field in row else None))
    return replace(card, findings=tuple(ok), unverified=tuple(bad))


def join_rules(result: TermsResult, rules: dict[int, tuple[dict, ...]]) -> TermsResult:
    """Join verified findings to the frozen input: a finding naming no live rule of its card (or a null rule_id
    outside ``missing_rule``) becomes unverified (``未知規則``); the ``system`` side is the input rule's value for a
    rule-row field and None otherwise — the model's ``system`` claim is never kept for a verified finding."""
    return replace(result, cards=tuple(_join_card(c, rules.get(c.account_id, ())) for c in result.cards))


def _q(text: str) -> str:
    return " ".join(text.split())


def _f(f: Finding, system: bool) -> dict:
    out = {"rule_id": f.rule_id, "field": f.field, "site": f.site, "source": f.source, "quote": _q(f.quote),
           "reason": f.reason}
    if system:
        out["system"] = f.system
    return out


def _sorted(fs: tuple[Finding, ...], system: bool = True) -> list[dict]:
    """``system`` False for unverified findings: there it is the model's claim, which is never shown, and its
    drift alone must not make the card news (#286)."""
    return sorted((_f(f, system) for f in fs), key=lambda d: (
        d["rule_id"] if d["rule_id"] is not None else -1, d["field"], d["source"],
        d["site"] or "", d.get("system") or "", d["quote"]))


def _canon(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(card: CardResult, tier: str) -> str:
    if tier == "signal":
        obj: dict = {"notes": _q(card.notes)}
    else:
        pe, nt = card.current_period_end, card.next_terms
        obj = {
            "status": card.status,
            # the date only: the model quotes another sentence or URL form of the same page on most runs (#287)
            "current_period_end": None if pe is None else pe.date,
            "findings": _sorted(card.findings),
            "unverified": _sorted(card.unverified, system=False),
            "next_terms": None if nt is None else {
                "announced": nt.announced, "period": list(nt.period),
                "rules": sorted(({"name": r.get("name"), "rate": _dec(r.get("rate")),
                                  "cap": _dec(r.get("cap")), "notes": _q(r["notes"]) if r.get("notes") else None}
                                 for r in nt.rules), key=_canon),
                "source": nt.source, "quote": None if nt.quote is None else _q(nt.quote)},
            "next_terms_unverified_url": (card.next_terms_unverified_url or "").strip() or None,
        }
    return hashlib.sha256(_canon(obj).encode("utf-8")).hexdigest()
