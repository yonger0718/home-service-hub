"""Firstrade import status (OpenSpec add-firstrade-import-batches, D11), read from the portfolio API's batches summary
only and rendered as notice lines: counts and days, never a symbol, an amount or a file name.

Isolated like the 國泰 section (notify/cathay.py): its own client, body cap, request deadline and strict checks of the
fields it reads; any failure collapses to the single unreadable line. Fields it does not know are ignored, so the
summary may grow.

Every line stands for one state, and its text names all of that state: a line whose text was sent already says nothing
new (notify/dedupe.py `apply_firstrade`).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import httpx

from .cathay import _Deadline, _get_bounded, _is_int, _timestamp
from .config import NotifyConfig, read_token

SUMMARY_PATH = "/api/portfolio/imports/batches/summary"
RUN_MISSING_AFTER = timedelta(days=2)
WAITING, UNREADABLE = "waiting", "unreadable"
UNREADABLE_TEXT = "Firstrade 匯入狀態讀不到"


@dataclass(frozen=True)
class FirstradeLine:
    kind: str  # one of: waiting, gap, skipped, mail, run, unreadable; at most one line of each
    text: str

    @property
    def key(self) -> str:
        return f"firstrade:{self.kind}:{self.text}"


def _count(data: dict, key: str) -> int:
    if not _is_int(data[key]):
        raise ValueError(key)
    return data[key]


def _day(value: object) -> date:
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("day")
    return date.fromisoformat(value)


def _waiting_line(data: dict) -> list[FirstradeLine]:
    waiting, new, flagged, held = (_count(data, key) for key in ("waiting", "rows_new", "rows_flagged", "rows_held"))
    if not waiting:
        return []
    parts = [f"新增 {new} 筆"] + ([f"需要檢查 {flagged} 筆"] if flagged else []) + ([f"保留 {held} 筆"] if held else [])
    return [FirstradeLine(WAITING, f"{waiting} 批等待確認：{'、'.join(parts)}")]


def _mail_line(reminder: object) -> list[FirstradeLine]:
    if reminder is None:
        return []
    if not isinstance(reminder, dict):
        raise ValueError("mail_reminder")
    days, first, last = _count(reminder, "days"), _day(reminder["first_day"]), _day(reminder["last_day"])
    span = f"{first:%m/%d}" if first == last else f"{first:%m/%d}–{last:%m/%d}"
    return [FirstradeLine("mail", f"有 {days} 天的交易通知信還沒有對應的匯入檔（{span}）")]


def _run_lines(run: object, now: datetime) -> list[FirstradeLine]:
    if run is None:
        return [FirstradeLine("run", "匯入資料夾還沒有檢查過")]
    if not isinstance(run, dict) or run["result"] not in ("ok", "failed"):
        raise ValueError("last_folder_run")
    finished_at, skipped = _timestamp(run["finished_at"]), _count(run, "files_skipped")
    lines = [FirstradeLine("skipped", f"匯入資料夾有 {skipped} 個檔案無法使用，已略過")] if skipped else []
    if now - finished_at > RUN_MISSING_AFTER:
        lines.append(FirstradeLine("run", "匯入資料夾超過兩天沒有檢查"))
    elif run["result"] == "failed":
        lines.append(FirstradeLine("run", "匯入資料夾上次檢查失敗"))
    return lines


def _lines(data: dict, now: datetime) -> list[FirstradeLine]:
    gaps = _count(data, "coverage_gaps")
    return [
        *_waiting_line(data),
        *([FirstradeLine("gap", f"{gaps} 批與之前的匯入不連續，中間可能缺資料")] if gaps else []),
        *_mail_line(data["mail_reminder"]),
        *_run_lines(data["last_folder_run"], now),
    ]


def firstrade_lines(
    cfg: NotifyConfig,
    now: datetime,
    client_factory: Callable[..., httpx.Client] | None = None,
) -> list[FirstradeLine] | None:
    """The current state, sent before or not; None when the section is off."""
    if cfg.portfolio_base is None:
        return None
    factory = client_factory if client_factory is not None else httpx.Client
    unreadable = [FirstradeLine(UNREADABLE, UNREADABLE_TEXT)]
    client = None
    abandoned = False
    try:
        options: dict = {"base_url": cfg.portfolio_base, "timeout": 10}
        if cfg.portfolio_token_file is not None:  # an unreadable file is the unreadable line, never a raise
            options["headers"] = {"Authorization": f"Bearer {read_token(cfg.portfolio_token_file)}"}
        client = factory(**options)
        try:
            data = _get_bounded(client, SUMMARY_PATH)
        except _Deadline:
            abandoned = True  # a blocked thread may still hold the client: do not close it under that thread
            raise
        result = _lines(data, now)
    except Exception:
        result = unreadable
    if client is not None and not abandoned:
        try:
            client.close()
        except Exception:  # cleanup failure is part of the isolated step: collapse, never raise
            result = unreadable
    return result
