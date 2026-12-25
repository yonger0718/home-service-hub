"""Daily dedupe (spec §5.6): keep only what passes a trigger, return the trigger-key set and the updated state."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

from .debits import DailyReport, DebitItem
from .firstrade import UNREADABLE, WAITING, FirstradeLine
from .state import SentLine, SourceState, State, StatementState

FIRSTRADE_REPEAT = {WAITING: timedelta(days=3)}  # a line of another kind is sent once per state


def _item_keys(items: list[DebitItem], state: State, today: date) -> set[str]:
    keys: set[str] = set()
    for it in items:
        known = state.statements.get(it.key)
        if known is None or known.first_notified in (None, today):  # today: stable across same-day re-runs
            keys.add(f"new:{it.key}")
        if it.debit_day == today:
            keys.add(f"today:{it.key}")
        if it.overdue_days > 0 or it.unpaid_reason or it.from_rule:
            keys.add(f"overdue:{it.key}")
    return keys


def apply(report: DailyReport, state: State, today: date) -> tuple[DailyReport, State, frozenset[str]]:
    """Pure: returns (filtered report, updated copy of state, trigger keys). A passing block keeps all its items."""
    new = replace(state, statements=dict(state.statements), sources=dict(state.sources),
                  skips_seen=set(state.skips_seen))
    keys: set[str] = set()
    blocks, cleared = [], []
    # Keys of today's last send that this run cannot re-derive from state alone (the send consumed them): a same-day
    # re-run must reproduce the same key set, or it would resend (spec §5.6, Ruling 17).
    last = state.last_send
    sent_today = last.triggers if last is not None and last.day == today else frozenset()

    for blk in report.blocks:
        bkeys = _item_keys(blk.items, state, today)
        if blk.shortfall is not None and blk.shortfall > 0:
            bkeys.add(f"short:{blk.account_id}")
        prev = state.sources.get(blk.account_id)
        if prev is not None and prev.last_shortfall is not None and blk.shortfall is None:
            keys.add(f"cleared:{blk.account_id}")
            cleared.append(blk)
        elif blk.shortfall is None and f"cleared:{blk.account_id}" in sent_today:
            keys.add(f"cleared:{blk.account_id}")  # announced earlier today: key kept, line not repeated
        if bkeys:
            blocks.append(blk)
            keys |= bkeys
        new.sources[blk.account_id] = SourceState(last_shortfall=blk.shortfall)

    shown = {b.account_id for b in report.blocks}
    for sid, src in state.sources.items():  # block gone entirely: forget the shortfall, nothing to render
        if sid not in shown and src.last_shortfall is not None:
            new.sources[sid] = SourceState(last_shortfall=None)

    mkeys = _item_keys(report.manual, state, today)
    manual = report.manual if mkeys else []
    keys |= mkeys

    skips = [s for s in report.skips if s.event_id not in state.skips_seen]  # rendered once per event id
    keys |= {f"skip:{s.event_id}" for s in report.skips}  # keyed while in the report, seen or not (Ruling 17)
    new.skips_seen |= {s.event_id for s in skips}

    for it in [i for b in blocks for i in b.items] + manual:
        if it.key not in new.statements or new.statements[it.key].first_notified is None:
            new.statements[it.key] = StatementState(first_notified=today)

    out = replace(report, blocks=blocks, manual=manual, skips=skips, cleared=cleared)
    return out, new, frozenset(keys)


def apply_firstrade(lines: list[FirstradeLine], state: State, today: date) -> tuple[list[FirstradeLine], State]:
    """Pure: the lines to send and the updated copy of state. A line passes when its state (its text) is not the one
    last sent for its kind, when it was sent earlier today (a same-day re-run must find the same trigger keys), or
    when its kind is repeated and that is due. A kind with no line is forgotten: if it comes back it is news. While
    the summary cannot be read nothing is known about the other kinds, so what was sent of them is kept."""
    sent: dict[str, SentLine] = {}
    if any(line.kind == UNREADABLE for line in lines):
        sent = dict(state.firstrade_sent)
    out = []
    for line in lines:
        last = state.firstrade_sent.get(line.kind)
        repeat = FIRSTRADE_REPEAT.get(line.kind)
        if (last is None or last.text != line.text or last.day == today
                or (repeat is not None and today - last.day >= repeat)):
            out.append(line)
            last = SentLine(line.text, today)
        sent[line.kind] = last
    return out, replace(state, firstrade_sent=sent)
