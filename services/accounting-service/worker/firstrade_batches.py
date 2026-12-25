"""Firstrade folder job: post every new file of one Drive folder to the portfolio service, which keeps it as a waiting
import batch with a preview. Posting a file, the mail days and the run report are all this job can do; what becomes of
a batch is the owner's decision, made elsewhere.

The service recognises a file by its content; the job never looks at the name. A file is handled once: the state file
keeps its Drive id and SHA-256 (and md5, so that an unchanged file is not downloaded again). Nothing in the folder is
deleted, moved or renamed.

Mail days (optional). FIRSTRADE_MAIL_DAYS_FILE names a JSON file in Drive written by a script outside this repository:

    {"version": 1, "days": ["2026-03-02", "2026-03-03"]}

`days` holds the New York calendar days on which the broker sent a trade mail, as YYYY-MM-DD, at most 400 of them.
These two keys are the whole format: a file with any other key or value is refused with the error kind `mail_days_file`
and the run goes on without mail days.

Output and log lines carry counts, the result and error kinds only: no file name, Drive id, URL or content.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import date, datetime, timezone

import httpx

from worker import inbox, parser
from worker.config import WorkerConfig
from worker.drive import Drive, DownloadError, ListingError, Listed

log = logging.getLogger("worker")

LATCH = "firstrade-batches-disabled.json"
LOCK = ".firstrade-batches.lock"
STATE = "firstrade-batches-state.json"
FAILURES = "firstrade-batches-failures.json"  # days with a failed intake; apart from the state, so a corrupt state counts too
STAGE_PREFIX = "firstrade-batches-"
ENDPOINT = "/api/portfolio/imports/batches"
TIMEOUT_S = 60
FAILED_DAYS_TO_LATCH = 3
MAX_FILE_BYTES = 5 * 1024 * 1024  # what the service takes
MAX_MAIL_DAYS_BYTES = 64 * 1024
MAX_MAIL_DAYS = 400
MAX_COUNT = 10_000  # what the run report takes

NOT_AN_EXPORT = frozenset({"not_firstrade", "unreadable_file"})  # 422: the file itself; another try changes nothing
NOT_NOW = frozenset({"broker_synced", "broker_switching"})  # 409: no file of this broker is taken; the next run tries
COUNTS = ("files_seen", "files_posted", "files_known", "files_skipped", "files_failed")


class FirstradeDisabled(RuntimeError):
    """Failed days in a row latched the job; removing the latch file or a clean `--unlatch` run enables it again."""


class AlreadyRunning(RuntimeError):
    """Another firstrade-batches run holds the lock."""


class FirstradeError(RuntimeError):
    """A failure identified by a short code only."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _send(http: httpx.Client, method: str, path: str, **kwargs) -> httpx.Response:
    failed = False
    try:
        response = http.request(method, path, **kwargs)
    except httpx.HTTPError:
        failed = True
    if failed:  # raised outside the except block: the httpx error (and its request URL) is not the context
        raise FirstradeError("portfolio_unreachable")
    return response


def _json(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        body = None
    return body if isinstance(body, dict) else {}


def _mail_days(data: bytes) -> list[str]:
    """The days of a mail days file, which must hold exactly the documented format."""
    try:
        body = json.loads(data.decode("utf-8"))
        if not isinstance(body, dict) or set(body) != {"version", "days"}:
            raise ValueError
        days = body["days"]
        if type(body["version"]) is not int or body["version"] != 1:
            raise ValueError
        if not isinstance(days, list) or len(days) > MAX_MAIL_DAYS:
            raise ValueError
        for day in days:
            if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
                raise ValueError
            date.fromisoformat(day)
        return sorted(set(days))
    except (ValueError, RecursionError):
        raise FirstradeError("mail_days_file") from None


class _Job:
    def __init__(self, cfg: WorkerConfig, http: httpx.Client, drive: Drive):
        self.cfg, self.http, self.drive = cfg, http, drive
        self.state: dict[str, dict] = {}
        self.codes: list[str] = []
        self.intake_failed = False  # the folder's files could not all be dealt with; this is what the latch counts
        self.counts = dict.fromkeys(COUNTS, 0)
        self._staged = 0

    def fail(self, code: str, *, intake: bool = True) -> None:
        log.info("firstrade-batches: %s", code)
        if code not in self.codes:
            self.codes.append(code)
        self.intake_failed = self.intake_failed or intake

    def summary(self) -> dict:
        return {"result": "failed" if self.codes else "ok", **self.counts, "codes": self.codes}

    def load_state(self) -> None:
        path = self.cfg.state_dir / STATE
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            raise FirstradeError("state_file")
        self.state = data

    def remember(self, item: Listed, sha: str, outcome: str) -> None:
        self.state[f"{item.drive_file_id}:{sha}"] = {
            "outcome": outcome, "md5": item.md5, "at": datetime.now(timezone.utc).isoformat()}
        parser.write_private_json(self.cfg.state_dir, self.cfg.state_dir / STATE, self.state)

    def handled(self, item: Listed) -> str | None:
        """The outcome of a listed file handled before with the same Drive id and bytes."""
        for key, entry in self.state.items():
            if key.rpartition(":")[0] == item.drive_file_id and isinstance(entry, dict) and entry.get("md5") == item.md5:
                return entry.get("outcome")
        return None

    def sweep_staging(self) -> None:
        """Remove this job's own files left behind by a crashed run (other jobs' files are not ours)."""
        if self.cfg.staging_dir.is_dir():
            for stale in self.cfg.staging_dir.glob(f"{STAGE_PREFIX}*"):
                stale.unlink(missing_ok=True)

    def fetch(self, item: Listed, max_bytes: int) -> bytes:
        self._staged += 1
        staged = self.cfg.staging_dir / f"{STAGE_PREFIX}{os.getpid()}-{self._staged}"
        try:
            return self.drive.fetch(item, staged, max_bytes=max_bytes)
        except (DownloadError, inbox.VerifyError, OSError):
            raise FirstradeError("drive_download") from None

    def post(self, item: Listed) -> None:
        """Post one file. A `FirstradeError` leaves it unhandled: the next run tries again."""
        data = self.fetch(item, MAX_FILE_BYTES)
        response = _send(self.http, "POST", ENDPOINT, files={"file": (item.name, data, "text/csv")})
        status, body = response.status_code, _json(response)
        detail = body.get("detail") if isinstance(body.get("detail"), str) else None
        if status in (200, 201):
            if not isinstance(body.get("id"), int):
                raise FirstradeError("portfolio_body")
            outcome = "posted" if status == 201 else "known"
        elif status == 422 and detail in NOT_AN_EXPORT:
            outcome = "skipped"
        elif status == 409 and detail in NOT_NOW:
            log.info("firstrade-batches: %s", detail)
            return
        else:
            raise FirstradeError(f"portfolio_http_{status}")
        try:
            self.remember(item, hashlib.sha256(data).hexdigest(), outcome)
        except OSError:
            # This file fails and is tried again; the service answers a file it has as known. The others go on.
            raise FirstradeError("state_write") from None
        self.counts[f"files_{outcome}"] += 1

    def files(self) -> None:
        folder = f"{self.cfg.drive_root}/{self.cfg.firstrade_folder}"
        items = self.drive._list_root("firstrade", folder, extensions=("",), allow_no_md5=True)
        items = [i for i in items if f"{self.cfg.firstrade_folder}/{i.path}" != self.cfg.firstrade_mail_days_file]
        self.counts["files_seen"] = len(items)
        for item in sorted(items, key=lambda i: i.path):
            before = self.handled(item)
            if before == "skipped" or item.size > MAX_FILE_BYTES or not item.md5:
                # Counted on every run while it lies in the folder. A document in Drive's own format has no md5.
                self.counts["files_skipped"] += 1
            elif before is not None:
                self.counts["files_known"] += 1
            else:
                try:
                    self.post(item)
                except FirstradeError as exc:
                    self.counts["files_failed"] += 1
                    self.fail(exc.code)

    def mail_days(self) -> None:
        if self.cfg.firstrade_mail_days_file is None:
            return
        try:
            listed = self.drive._list_root(
                "firstrade", f"{self.cfg.drive_root}/{self.cfg.firstrade_mail_days_file}", extensions=("",))
        except ListingError:
            raise FirstradeError("mail_days_listing") from None
        if len(listed) != 1:  # a path that names a folder lists what is in it
            raise FirstradeError("mail_days_listing")
        if listed[0].size > MAX_MAIL_DAYS_BYTES:
            raise FirstradeError("mail_days_file")
        days = _mail_days(self.fetch(listed[0], MAX_MAIL_DAYS_BYTES))
        response = _send(self.http, "PUT", f"{ENDPOINT}/mail-days", json={"days": days})
        if response.status_code != 200:
            raise FirstradeError(f"portfolio_http_{response.status_code}")

    def run(self) -> None:
        self.sweep_staging()
        self.load_state()
        # A problem with the mail days fails the run and is reported, but it is not a failed intake: it must never
        # latch the job and so stop the files from being taken in.
        for step, listing_code, intake in (
            (self.files, "drive_listing", True), (self.mail_days, "mail_days_listing", False),
        ):
            try:
                step()
            except FirstradeError as exc:
                self.fail(exc.code, intake=intake)
            except ListingError:
                self.fail(listing_code, intake=intake)
            except Exception as exc:  # noqa: BLE001 — kept at the step, so that the mail days stay no intake failure
                log.info("firstrade-batches: internal error (%s)", type(exc).__name__)
                self.fail("internal_error", intake=intake)

    def report(self) -> None:
        body = {"result": "failed" if self.codes else "ok", "error_kind": self.codes[0] if self.codes else None,
                **{name: min(count, MAX_COUNT) for name, count in self.counts.items()}}
        try:
            self.http.post(f"{ENDPOINT}/folder-runs", json=body).raise_for_status()
        except httpx.HTTPError as exc:  # the report is best effort: it must not change the run's result
            log.info("firstrade-batches: run report not posted (%s)", type(exc).__name__)


def _failed_days(cfg: WorkerConfig) -> set[str]:
    try:
        days = json.loads((cfg.state_dir / FAILURES).read_text(encoding="utf-8"))["failed_days"]
        if not isinstance(days, list):
            return set()
        return {date.fromisoformat(day).isoformat() for day in days}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return set()


def _count_result(cfg: WorkerConfig, job: _Job, today: date) -> None:
    """Count the days on which the intake failed, with no run in between whose intake worked. The third such day
    writes the latch and starts the count again for after it is removed. The days need not follow each other: a
    day on which the job did not run at all neither counts nor clears.

    Days, not runs: the job runs many times a day, and an outage of an hour or two must not switch it off.
    """
    days = _failed_days(cfg) | {today.isoformat()} if job.intake_failed else set()
    if len(days) >= FAILED_DAYS_TO_LATCH:
        parser.write_private_json(cfg.state_dir, cfg.state_dir / LATCH,
                                  {"reason": job.codes[0], "at": datetime.now(timezone.utc).isoformat()})
        days = set()
    parser.write_private_json(cfg.state_dir, cfg.state_dir / FAILURES, {"failed_days": sorted(days)})


def run(cfg: WorkerConfig, *, portfolio_http: httpx.Client, drive: Drive, unlatch: bool = False,
        today: date | None = None) -> dict:
    """One run under the job's lock; failures become codes, never exceptions. `today` (UTC) is what the latch counts."""
    latch = cfg.state_dir / LATCH
    with inbox.job_lock(cfg.state_dir, LOCK, AlreadyRunning):
        if latch.exists() and not unlatch:
            raise FirstradeDisabled("remove the latch file, or run `python -m worker firstrade-batches --unlatch`")
        job = _Job(cfg, portfolio_http, drive)
        try:
            job.run()
        except FirstradeError as exc:
            job.fail(exc.code)
        except Exception as exc:  # noqa: BLE001 — the run report still goes out; the class name is the only detail
            log.info("firstrade-batches: internal error (%s)", type(exc).__name__)
            job.fail("internal_error")
        _count_result(cfg, job, today or datetime.now(timezone.utc).date())
        if unlatch and not job.codes:
            latch.unlink(missing_ok=True)
        job.report()
        return job.summary()
