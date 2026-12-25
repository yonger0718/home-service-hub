"""python -m notify daily|weekly [--as-of D] [--dry-run] [--send] [--config P] | failed <unit>.

Exit codes: 0 sent or nothing to send, 1 failure, 2 bad arguments. A failing --send run only writes
`last_failure.txt` (the systemd OnFailure unit delivers it through `failed`).
"""
from __future__ import annotations

import argparse
import errno
import os
import sys
import traceback
from dataclasses import replace
from datetime import date, datetime, time
from pathlib import Path

import httpx

from . import send
from . import terms as terms_cmd
from .api import TZ, ApiError, ReadClient, fetch_daily, fetch_finance, fetch_weekly
from .cathay import cathay_lines
from .config import ConfigError, NotifyConfig, load_config, read_token
from .cycles import CalendarExhausted
from .debits import build_daily
from .dedupe import apply, apply_firstrade
from .digest import build_weekly
from .finance import build_finance
from .firstrade import firstrade_lines
from .hermes_run import HermesError
from .render import render_daily, render_failure, render_weekly
from .sinopac_futures import futures_lines
from .state import LastSend, load_state, save_state
from .terms_parse import TermsParseError
from .terms_state import TermsStateError

# the finance summary's own isolation: anything it raises is reduced to its type name, never the text
FINANCE_FAILURES = (ApiError, CalendarExhausted, KeyError, TypeError, ValueError, ArithmeticError)
DEFAULT_CONFIG = "~/.config/homehub-notify.toml"
# OSError last: the backstop for file work that has no error class of its own (state files, a full disk)
FAILURES = (ApiError, CalendarExhausted, ConfigError, httpx.HTTPError, send.SendError,
            HermesError, TermsParseError, TermsStateError, terms_cmd.TermsArchiveError, OSError)


def failure_path(cfg: NotifyConfig) -> Path:
    return cfg.state_file.with_name("last_failure.txt")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="notify")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("daily", "weekly"):
        s = sub.add_parser(name)
        s.add_argument("--as-of", type=date.fromisoformat, default=None)
        mode = s.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true")
        mode.add_argument("--send", action="store_true")
        s.add_argument("--config", default=DEFAULT_CONFIG)
    t = sub.add_parser("terms")
    t.add_argument("--cause", required=True, choices=("monthly", "year-end"))
    t.add_argument("--as-of", type=date.fromisoformat, default=None)
    tmode = t.add_mutually_exclusive_group()
    tmode.add_argument("--dry-run", action="store_true")
    tmode.add_argument("--send", action="store_true")
    t.add_argument("--config", default=DEFAULT_CONFIG)
    f = sub.add_parser("failed")
    f.add_argument("unit")
    f.add_argument("--config", default=DEFAULT_CONFIG)
    return p


def _short(exc: Exception) -> str:
    """Exception class plus the safe detail: the HTTP status / reason, or for ConfigError (names the key or the
    config path, never a value) and CalendarExhausted (names the dates) the message itself."""
    if isinstance(exc, (HermesError, TermsParseError, TermsStateError, terms_cmd.TermsArchiveError)):
        return f"{type(exc).__name__} {exc.reason} {exc.archive}"  # stage + archive dir only, never output text
    if isinstance(exc, OSError):
        return _os_error(exc)
    if isinstance(exc, (ConfigError, CalendarExhausted)):
        detail = str(exc)
    else:
        detail = getattr(exc, "status", None) or getattr(exc, "reason", None) or ""
    return f"{type(exc).__name__} {detail}".strip()


def _os_error(exc: OSError) -> str:
    """Class and errno name only: the message and the filename of an OSError can hold a path. The errno name is
    given for the built-in classes; elsewhere (ssl, socket) the number means something else."""
    name = errno.errorcode.get(exc.errno or 0, "") if type(exc).__module__ == "builtins" else ""
    return f"{type(exc).__name__} {name}".strip()


def _where(exc: BaseException) -> str:
    """Source file and line that raised, for the journal: the backstop has no traceback to show."""
    frames = traceback.extract_tb(exc.__traceback__)
    return f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "?"


def _write_failure(cfg: NotifyConfig, line: str) -> None:
    path = failure_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(line)
    os.chmod(path, 0o600)


def _run(args: argparse.Namespace, cfg: NotifyConfig, today: date) -> None:
    token = read_token(cfg.token_file)
    state = load_state(cfg.state_file)
    # Own isolated steps, before the debit items: each never raises and returns None when the section is off. The
    # reference time is the notifier's own 07:00 slot of the as-of day, so --as-of previews are deterministic.
    cathay_now = datetime.now(TZ) if args.as_of is None else datetime.combine(today, time(7, 0), TZ)
    cathay = cathay_lines(cfg, cathay_now) or []
    futures = futures_lines(cfg, cathay_now) or []
    firstrade = firstrade_lines(cfg, cathay_now) or []
    with httpx.Client(base_url=cfg.api_base, timeout=30) as http:
        client = ReadClient(http, token)
        if args.command == "daily":
            report, state, keys = apply(build_daily(fetch_daily(client, today), cfg), state, today)
            firstrade, state = apply_firstrade(firstrade, state, today)
            report = replace(report, cathay=cathay, futures=futures, firstrade=firstrade)
            keys = keys | {line.key for line in [*cathay, *futures, *firstrade]}
            messages = render_daily(report, cfg)
            items = sum(len(b.items) for b in report.blocks) + len(report.manual)
            items += len(cathay) + len(futures) + len(firstrade)
            last = state.last_send
            if last is not None and last.day == today and last.triggers == keys:
                messages = []  # same triggers already sent today
            elif messages:
                state.last_send = LastSend(today, keys)
        else:
            snap = fetch_weekly(client, today)
            # the digest lists all that is open, as for the other sections; it leaves the daily's record alone
            weekly = replace(build_weekly(snap, cfg, state.last_daily_run), cathay=cathay, futures=futures,
                             firstrade=firstrade)
            if cfg.weekly_finance:
                try:
                    finance = build_finance(fetch_finance(client, today), snap, cfg,
                                            last_net_worth=state.last_weekly_net_worth,
                                            open_cases=sum(a.count for a in weekly.open_cases))
                    weekly = replace(weekly, finance=finance)
                except FINANCE_FAILURES as exc:
                    weekly = replace(weekly, finance_error=True)
                    print(f"weekly: finance summary skipped ({type(exc).__name__})", file=sys.stderr)
            messages = render_weekly(weekly, cfg)
    if not args.send:
        print("\n---\n".join(messages))
        return
    send.deliver(messages, cfg.discord_target)
    now = datetime.now(TZ)
    if args.command == "daily":
        state = replace(state, last_daily_run=now)
    else:
        state = replace(state, last_weekly_run=now)
        if weekly.finance is not None:
            state = replace(state, last_weekly_net_worth=weekly.finance.net_worth)
    save_state(cfg.state_file, state)
    failure_path(cfg).unlink(missing_ok=True)  # a stale reason must not be resent later
    noun = "message" if len(messages) == 1 else "messages"
    if args.command == "daily":
        print(f"daily: {items} items, sent {len(messages)} {noun}" if messages else "daily: nothing to send",
              file=sys.stderr)
    else:
        print(f"weekly: sent {len(messages)} {noun}", file=sys.stderr)


def _failed(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(Path(args.config).expanduser())
        path = failure_path(cfg)
        text = None
        try:
            text = path.read_text(encoding="utf-8").strip() or None
        except OSError:
            pass
        text = text or render_failure(f"{args.unit} 非正常結束，請看 journalctl --user -u {args.unit}")
        send.deliver([text], cfg.discord_target)
        path.unlink(missing_ok=True)
    except (ConfigError, send.SendError, OSError) as exc:
        print(f"failed: {type(exc).__name__}", file=sys.stderr)
    return 0


def _fail(args: argparse.Namespace, cfg: NotifyConfig | None, today: date, exc: Exception) -> int:
    # command + as-of date first, so a stale file from a hand run is identifiable
    line = render_failure(f"{args.command} {today.isoformat()} {_short(exc)}")
    print(line, file=sys.stderr)
    if isinstance(exc, OSError):
        print(f"(at {_where(exc)})", file=sys.stderr)  # stderr only, never the failure file
    if args.send and cfg is not None:
        try:
            _write_failure(cfg, line)
        except OSError as werr:  # a full disk must not turn the notice into a traceback
            print(f"failure file not written: {_os_error(werr)}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if args.command == "failed":
        return _failed(args)
    cfg = None
    today = args.as_of or datetime.now(TZ).date()
    try:
        cfg = load_config(Path(args.config).expanduser(), with_terms=args.command == "terms")
        if args.command == "terms":
            terms_cmd.run_terms(args, cfg, today)
        else:
            _run(args, cfg, today)
    except ConfigError as exc:
        if args.command == "terms" and (str(exc) == "terms" or str(exc).startswith("terms.")):
            print(f"terms: config {exc}", file=sys.stderr)  # a setup problem, not a run failure: no failure file
            return 2
        return _fail(args, cfg, today, exc)
    except FAILURES as exc:
        return _fail(args, cfg, today, exc)
    return 0
