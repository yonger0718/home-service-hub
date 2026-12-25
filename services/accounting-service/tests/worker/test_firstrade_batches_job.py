"""`python -m worker firstrade-batches` (OpenSpec add-firstrade-import-batches, folder job): fake Drive, fake portfolio.
Invented data only."""
import fcntl
import hashlib
import json
import logging
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest

from worker import cli, config, firstrade_batches
from worker.drive import Drive
from worker.runner import FakeRunner, Result

FOLDER = "投資/import-test"
MAIL_FILE = "投資/mail-days-test.json"
ENDPOINT = "/api/portfolio/imports/batches"
STATEMENT_UNITS = Path(__file__).resolve().parents[2] / "deploy" / "statements"


class Portfolio:
    """The portfolio API: `reply(bytes)` answers a posted file."""

    def __init__(self):
        self.reply = lambda data: httpx.Response(201, json={"id": 1, "state": "waiting"})
        self.days_reply = httpx.Response(200, json={"stored": 1, "known": 0, "ignored": 0})
        self.requests: list[tuple[str, str]] = []
        self.posted: list[bytes] = []
        self.runs: list[dict] = []
        self.days: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if request.url.path == f"{ENDPOINT}/folder-runs":
            self.runs.append(json.loads(request.content))
            return httpx.Response(201, json={})
        if request.url.path == f"{ENDPOINT}/mail-days":
            self.days.append(json.loads(request.content))
            return self.days_reply
        assert (request.method, request.url.path) == ("POST", ENDPOINT)
        head, _, rest = request.content.partition(b"\r\n\r\n")
        assert b'name="file"' in head
        data = rest.rsplit(b"\r\n--", 1)[0]
        self.posted.append(data)
        out = self.reply(data)
        if isinstance(out, Exception):
            raise out
        return out


class World:
    def __init__(self, tmp_path, env=None):
        self.cfg = config.load({"STATEMENT_STATE_DIR": str(tmp_path / "state"), "FIRSTRADE_DRIVE_FOLDER": FOLDER,
                                "STATEMENT_PORTFOLIO_API_URL": "http://portfolio.test", **(env or {})})
        self.files: dict[str, tuple[str, bytes | None]] = {}  # Drive id -> name, bytes (None: a Drive document)
        self.sizes: dict[str, int] = {}
        self.mail: bytes | None = None
        self.list_rc = 0
        self.fail_ids: set[str] = set()
        self.portfolio = Portfolio()
        self.runner = FakeRunner({"rclone": self._rclone})

    @staticmethod
    def _row(fid, name, data, size=None):
        md5 = {} if data is None else {"Hashes": {"md5": hashlib.md5(data).hexdigest()}}
        return {"Path": name, "Name": name, "Size": size or (-1 if data is None else len(data)), "ID": fid, **md5}

    def _rclone(self, args, stdin):
        if args[1] == "lsjson":
            path = args[-1].removeprefix("gdrive:財務對帳單/")
            if path == MAIL_FILE:
                if self.mail is None:
                    return Result(3, b"", b"")
                return Result(0, json.dumps([self._row("id-mail", "mail-days-test.json", self.mail)]).encode(), b"")
            assert path == FOLDER
            rows = [self._row(fid, name, data, self.sizes.get(fid)) for fid, (name, data) in self.files.items()]
            return Result(self.list_rc, json.dumps(rows).encode(), b"")
        assert args[1:3] == ["backend", "copyid"]  # nothing else is ever asked of Drive
        fid, dest = args[4], Path(args[5])
        assert dest.parent == self.cfg.staging_dir and dest.parent.stat().st_mode & 0o777 == 0o700
        if fid in self.fail_ids:
            dest.write_bytes(b"half")
            return Result(1, b"", b"")
        dest.write_bytes(self.mail if fid == "id-mail" else self.files[fid][1])
        return Result(0, b"", b"")

    def go(self, **kw):
        with httpx.Client(base_url="http://portfolio.test", transport=httpx.MockTransport(self.portfolio)) as http:
            summary = firstrade_batches.run(self.cfg, portfolio_http=http, drive=Drive(self.cfg, self.runner), **kw)
        staging = self.cfg.staging_dir
        assert not staging.exists() or list(staging.iterdir()) == []  # whatever happened, no copy is left
        return summary

    @property
    def downloads(self) -> list[str]:
        return [call[4] for call in self.runner.calls if call[1] == "backend"]

    @property
    def state(self) -> dict:
        path = self.cfg.state_dir / firstrade_batches.STATE
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    @property
    def latch(self) -> Path:
        return self.cfg.state_dir / firstrade_batches.LATCH


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


@pytest.fixture
def with_mail(tmp_path):
    return World(tmp_path, {"FIRSTRADE_MAIL_DAYS_FILE": MAIL_FILE})


def answer(status, detail=None):
    return httpx.Response(status, json={"id": 1} if detail is None else {"code": status, "detail": detail})


def counts(seen=0, posted=0, known=0, skipped=0, failed=0) -> dict:
    return dict(zip(firstrade_batches.COUNTS, (seen, posted, known, skipped, failed)))


def test_the_module_cannot_name_the_route_that_writes_the_ledger():
    assert "confirm" not in Path(firstrade_batches.__file__).read_text(encoding="utf-8").lower()


# ---------------------------------------------------------------- files


def test_a_new_file_is_posted_once_and_recorded(w):
    w.files["id-1"] = ("anything.bin", b"invented one")
    summary = w.go()
    assert summary == {"result": "ok", **counts(seen=1, posted=1), "codes": []}
    assert w.portfolio.posted == [b"invented one"]
    assert list(w.state) == [f"id-1:{hashlib.sha256(b'invented one').hexdigest()}"]
    assert w.portfolio.requests == [("POST", ENDPOINT), ("POST", f"{ENDPOINT}/folder-runs")]
    assert (w.cfg.state_dir / firstrade_batches.STATE).stat().st_mode & 0o777 == 0o600


def test_a_second_run_does_not_download_or_post_the_file_again(w):
    w.files["id-1"] = ("a.csv", b"invented one")
    w.go()
    assert w.go() == {"result": "ok", **counts(seen=1, known=1), "codes": []}
    assert len(w.portfolio.posted) == 1 and w.downloads == ["id-1"]


def test_changed_bytes_under_the_same_id_are_posted_again(w):
    w.files["id-1"] = ("a.csv", b"invented one")
    w.go()
    w.files["id-1"] = ("a.csv", b"invented two")
    assert w.go()["files_posted"] == 1
    assert w.portfolio.posted == [b"invented one", b"invented two"] and len(w.state) == 2


def test_a_file_the_service_knows_is_counted_as_known(w):
    w.files["id-1"] = ("a.csv", b"invented one")
    w.portfolio.reply = lambda data: answer(200)
    assert w.go() == {"result": "ok", **counts(seen=1, known=1), "codes": []}
    assert len(w.state) == 1


@pytest.mark.parametrize("detail", ["not_firstrade", "unreadable_file"])
def test_a_file_of_another_kind_is_skipped_handled_and_the_run_succeeds(w, detail):
    w.files = {"id-1": ("a.csv", b"invented one"), "id-2": ("b.csv", b"another kind")}
    w.portfolio.reply = lambda data: answer(422, detail) if data == b"another kind" else answer(201)
    assert w.go() == {"result": "ok", **counts(seen=2, posted=1, skipped=1), "codes": []}
    assert w.portfolio.runs == [{"result": "ok", "error_kind": None, **counts(seen=2, posted=1, skipped=1)}]
    # Not posted again, and still counted: the count says what lies in the folder and cannot be used.
    assert w.go() == {"result": "ok", **counts(seen=2, known=1, skipped=1), "codes": []}
    assert len(w.portfolio.posted) == 2


def test_a_file_over_5_mib_is_skipped_without_download(w):
    w.files = {"id-1": ("a.csv", b"x"), "id-2": ("b.csv", b"\n" * firstrade_batches.MAX_FILE_BYTES)}
    w.sizes["id-1"] = firstrade_batches.MAX_FILE_BYTES + 1
    assert w.go() == {"result": "ok", **counts(seen=2, posted=1, skipped=1), "codes": []}
    assert w.downloads == ["id-2"] and len(w.state) == 1


def test_a_document_in_drives_own_format_is_skipped_and_does_not_stop_the_others(w):
    w.files = {"id-1": ("sheet", None), "id-2": ("b.csv", b"invented one")}
    assert w.go() == {"result": "ok", **counts(seen=2, posted=1, skipped=1), "codes": []}


@pytest.mark.parametrize("detail", ["broker_synced", "broker_switching"])
def test_a_refused_broker_leaves_the_file_for_the_next_run(w, detail):
    w.files["id-1"] = ("a.csv", b"invented one")
    w.portfolio.reply = lambda data: answer(409, detail)
    assert w.go() == {"result": "ok", **counts(seen=1), "codes": []}
    assert w.state == {}
    w.portfolio.reply = lambda data: answer(201)
    assert w.go()["files_posted"] == 1


@pytest.mark.parametrize("reply, code", [
    (answer(500, "database_error"), "portfolio_http_500"),
    (answer(403, "scope"), "portfolio_http_403"),
    (answer(409, "ledger_busy"), "portfolio_http_409"),
    (answer(422, "calendar_not_covered"), "portfolio_http_422"),
    (httpx.Response(422, json={"detail": [{"msg": "x"}]}), "portfolio_http_422"),
    (httpx.Response(307, headers={"location": "http://elsewhere.test"}), "portfolio_http_307"),
    (httpx.Response(200, text="<html>"), "portfolio_body"),
    (httpx.ConnectError("http://portfolio.test refused"), "portfolio_unreachable"),
    (httpx.ReadTimeout("slow"), "portfolio_unreachable"),
])
def test_any_other_answer_fails_that_file_only_and_is_tried_again(w, reply, code):
    w.files = {"id-1": ("a.csv", b"bad"), "id-2": ("b.csv", b"good")}
    w.portfolio.reply = lambda data: reply if data == b"bad" else answer(201)
    assert w.go() == {"result": "failed", **counts(seen=2, posted=1, failed=1), "codes": [code]}
    assert w.portfolio.runs[-1] == {"result": "failed", "error_kind": code, **counts(seen=2, posted=1, failed=1)}
    assert [key.split(":")[0] for key in w.state] == ["id-2"]
    w.portfolio.reply = lambda data: answer(201)
    assert w.go() == {"result": "ok", **counts(seen=2, posted=1, known=1), "codes": []}


def test_a_failed_or_wrong_download_fails_the_file(w):
    w.files = {"id-1": ("a.csv", b"one"), "id-2": ("b.csv", b"two")}
    w.fail_ids = {"id-1"}
    w.sizes["id-2"] = 99  # the bytes are not the ones listed
    assert w.go() == {"result": "failed", **counts(seen=2, failed=2), "codes": ["drive_download"]}
    assert w.portfolio.posted == [] and w.state == {}


def test_a_failed_listing_or_a_corrupt_state_posts_nothing_and_is_reported(w):
    w.files["id-1"] = ("a.csv", b"invented one")
    w.list_rc = 1
    assert w.go()["codes"] == ["drive_listing"]
    w.list_rc = 0
    (w.cfg.state_dir / firstrade_batches.STATE).write_text("[")
    assert w.go()["codes"] == ["state_file"]
    assert w.portfolio.posted == []
    assert [run["error_kind"] for run in w.portfolio.runs] == ["drive_listing", "state_file"]


def test_an_unexpected_error_is_reported_by_kind(w, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    w.files["id-1"] = ("a.csv", b"invented one")
    monkeypatch.setattr(firstrade_batches._Job, "post", lambda self, item: 1 / 0)
    assert w.go()["codes"] == ["internal_error"]
    assert w.portfolio.runs[-1]["error_kind"] == "internal_error"


def test_a_copy_left_by_a_crashed_run_is_removed_and_other_jobs_files_are_kept(w):
    staging = firstrade_batches.inbox.private_dir(w.cfg.staging_dir)
    (staging / "firstrade-batches-1-1").write_bytes(b"old")
    (staging / "cathay-1-1.pdf").write_bytes(b"other")
    job = firstrade_batches._Job(w.cfg, None, None)
    job.sweep_staging()
    assert [p.name for p in staging.iterdir()] == ["cathay-1-1.pdf"]


# ---------------------------------------------------------------- lock and latch


def test_a_second_run_at_the_same_time_does_nothing(w):
    w.files["id-1"] = ("a.csv", b"invented one")
    firstrade_batches.inbox.private_dir(w.cfg.state_dir)
    with open(w.cfg.state_dir / firstrade_batches.LOCK, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        with pytest.raises(firstrade_batches.AlreadyRunning):
            w.go()
    assert w.portfolio.requests == [] and w.runner.calls == []


DAY = date(2026, 3, 2)


def days(n):
    return DAY + timedelta(days=n)


def test_failed_runs_on_three_days_in_a_row_latch_the_job_until_the_latch_is_removed(w):
    w.files["id-1"] = ("a.csv", b"invented one")
    w.list_rc = 1
    for n in range(3):
        assert not w.latch.exists()
        w.go(today=days(n))
    latch = json.loads(w.latch.read_text())
    assert latch["reason"] == "drive_listing" and set(latch) == {"reason", "at"}
    assert w.latch.stat().st_mode & 0o777 == 0o600
    w.list_rc = 0
    before = (len(w.portfolio.requests), len(w.runner.calls))
    with pytest.raises(firstrade_batches.FirstradeDisabled):
        w.go(today=days(3))
    assert (len(w.portfolio.requests), len(w.runner.calls)) == before

    w.latch.unlink()
    w.list_rc = 1
    w.go(today=days(3))
    assert not w.latch.exists()  # the count starts again
    w.list_rc = 0
    assert w.go(today=days(3))["files_posted"] == 1


def test_many_failed_runs_on_one_day_do_not_latch(w):
    """The job runs many times a day: an outage of a few hours is one failed day."""
    w.list_rc = 1
    for _ in range(12):
        w.go(today=DAY)
    w.go(today=days(1))
    assert not w.latch.exists()
    w.go(today=days(2))
    assert w.latch.exists()


def test_a_good_run_starts_the_count_again(w):
    for n, list_rc in enumerate((1, 1, 0, 1, 1)):
        w.list_rc = list_rc
        w.go(today=days(n))
    assert not w.latch.exists()


def test_a_corrupt_state_latches_too(w):
    firstrade_batches.inbox.private_dir(w.cfg.state_dir)
    (w.cfg.state_dir / firstrade_batches.STATE).write_text("[")
    for n in range(3):
        w.go(today=days(n))
    assert w.latch.exists()


def test_a_mail_days_problem_alone_never_latches(with_mail):
    """The run fails and says why, but the files keep being taken in."""
    with_mail.mail = b"not the format"
    for n in range(5):
        assert with_mail.go(today=days(n))["codes"] == ["mail_days_file"]
    assert not with_mail.latch.exists()
    with_mail.files["id-1"] = ("a.csv", b"invented one")
    assert with_mail.go(today=days(5))["files_posted"] == 1


def test_an_unexpected_error_in_the_mail_days_alone_never_latches(with_mail, monkeypatch):
    def crash(self):
        raise RuntimeError("invented")

    monkeypatch.setattr(firstrade_batches._Job, "mail_days", crash)
    with_mail.files["id-1"] = ("a.csv", b"invented one")
    assert with_mail.go(today=days(0)) == {"result": "failed", **counts(seen=1, posted=1), "codes": ["internal_error"]}
    for n in range(1, 5):
        assert with_mail.go(today=days(n))["codes"] == ["internal_error"]
    assert not with_mail.latch.exists()


def test_a_failures_file_in_another_form_counts_as_empty(w):
    firstrade_batches.inbox.private_dir(w.cfg.state_dir)
    path = w.cfg.state_dir / firstrade_batches.FAILURES
    w.list_rc = 1
    for raw in ('{"failed_days": {"2026-03-02": 1, "2026-03-03": 1}}', "[" * 100_000, '{"failed_days": ["x"]}'):
        path.write_text(raw)
        assert w.go(today=days(5))["codes"] == ["drive_listing"]
        assert not w.latch.exists()
        assert json.loads(path.read_text()) == {"failed_days": [days(5).isoformat()]}
    assert len(w.portfolio.runs) == 3  # the run report went out every time


def test_a_state_that_cannot_be_written_fails_that_file_and_the_others_go_on(w, monkeypatch):
    w.files["id-1"] = ("a.csv", b"invented one")
    w.files["id-2"] = ("b.csv", b"invented two")
    real = firstrade_batches._Job.remember
    refused = []

    def remember(self, item, sha, outcome):
        if not refused:
            refused.append(item.drive_file_id)
            raise OSError("invented")
        real(self, item, sha, outcome)

    monkeypatch.setattr(firstrade_batches._Job, "remember", remember)
    assert w.go(today=DAY) == {"result": "failed", **counts(seen=2, posted=1, failed=1), "codes": ["state_write"]}
    # the next run posts the first file again; the service knows it and says so
    w.portfolio.reply = lambda data: answer(200)
    again = w.go(today=DAY)
    assert (again["result"], again["files_known"]) == ("ok", 2)


def test_unlatch_clears_the_latch_only_after_a_clean_run(w):
    w.list_rc = 1
    for n in range(3):
        w.go(today=days(n))
    w.go(unlatch=True, today=days(3))
    assert w.latch.exists()
    w.list_rc = 0
    w.go(unlatch=True, today=days(3))
    assert not w.latch.exists()


# ---------------------------------------------------------------- mail days


def test_mail_days_are_sent_as_days_only(with_mail):
    with_mail.mail = b'{"version": 1, "days": ["2026-03-03", "2026-03-02", "2026-03-03"]}'
    assert with_mail.go()["codes"] == []
    assert with_mail.portfolio.days == [{"days": ["2026-03-02", "2026-03-03"]}]


def test_without_the_setting_no_mail_days_are_read(w):
    w.mail = b'{"version": 1, "days": []}'
    assert w.go()["codes"] == [] and w.portfolio.days == []


@pytest.mark.parametrize("raw", [
    b"", b"\xff", b"[]", b"[" * 60_000, b'{"days": []}', b'{"version": 2, "days": []}', b'{"version": true, "days": []}',
    b'{"version": 1, "days": [], "subject": "x"}', b'{"version": 1, "days": "2026-03-02"}',
    b'{"version": 1, "days": ["2026-02-30"]}', b'{"version": 1, "days": ["20260302"]}', b'{"version": 1, "days": [1]}',
    b'{"version": 1, "days": ["2026-03-02T00:00:00"]}', json.dumps({"version": 1, "days": ["2026-03-02"] * 401}).encode(),
    b" " * (64 * 1024 + 1),
])
def test_a_mail_days_file_in_another_form_is_refused_and_the_files_are_still_posted(with_mail, raw):
    with_mail.mail = raw
    with_mail.files["id-1"] = ("a.csv", b"invented one")
    assert with_mail.go() == {"result": "failed", **counts(seen=1, posted=1), "codes": ["mail_days_file"]}
    assert with_mail.portfolio.days == [] and with_mail.portfolio.runs[-1]["error_kind"] == "mail_days_file"


def test_a_missing_mail_days_file_and_a_refused_put_are_error_kinds(with_mail):
    assert with_mail.go()["codes"] == ["mail_days_listing"]
    with_mail.mail = b'{"version": 1, "days": []}'
    with_mail.portfolio.days_reply = httpx.Response(422, json={})
    assert with_mail.go()["codes"] == ["portfolio_http_422"]


def test_the_mail_days_are_sent_even_when_the_folder_cannot_be_listed(with_mail):
    with_mail.mail = b'{"version": 1, "days": ["2026-03-02"]}'
    with_mail.list_rc = 1
    assert with_mail.go()["codes"] == ["drive_listing"]
    assert len(with_mail.portfolio.days) == 1


def test_a_mail_days_file_inside_the_folder_is_not_an_import_file(tmp_path):
    w = World(tmp_path, {"FIRSTRADE_MAIL_DAYS_FILE": f"{FOLDER}/days.json"})
    w.files["id-1"] = ("days.json", b"{}")
    w.go()
    assert w.portfolio.posted == []


# ---------------------------------------------------------------- report, output, CLI


def test_a_report_that_cannot_be_posted_does_not_change_the_result(w):
    w.files["id-1"] = ("a.csv", b"invented one")
    inner = w.portfolio.__call__

    def handler(request):
        if request.url.path.endswith("/folder-runs"):
            raise httpx.ConnectError("down")
        return inner(request)

    w.portfolio = handler
    assert w.go()["result"] == "ok"


def test_output_state_and_logs_name_no_file(w, caplog):
    caplog.set_level(logging.DEBUG)
    cli.quiet_libraries()
    w.files = {"id-secret": ("private-name.csv", b"private content"), "id-other": ("private-too.csv", b"private bad")}
    w.portfolio.reply = lambda data: answer(500) if data.endswith(b"bad") else answer(201)
    text = json.dumps(w.go()) + caplog.text + json.dumps(w.portfolio.runs)
    for word in ("private", "id-secret", "id-other", "portfolio.test", FOLDER):
        assert word not in text
    assert "private" not in json.dumps(w.state)


def test_cli_exit_codes(tmp_path, monkeypatch, capsys):
    def load(**env):
        cfg = config.load({"STATEMENT_STATE_DIR": str(tmp_path / "s"), **env})
        monkeypatch.setattr(config, "load", lambda env=None: cfg)

    def fake(result):
        def run(cfg, **kw):
            if isinstance(result, Exception):
                raise result
            return {"codes": result, "unlatch": kw["unlatch"]}
        monkeypatch.setattr(firstrade_batches, "run", run)

    real_load = config.load
    fake([])
    load()
    assert cli.main(["firstrade-batches"]) == 2
    assert "FIRSTRADE_DRIVE_FOLDER" in capsys.readouterr().err
    monkeypatch.setattr(config, "load", real_load)
    load(FIRSTRADE_DRIVE_FOLDER=FOLDER, STATEMENT_PORTFOLIO_TOKEN_FILE=str(tmp_path / "absent"))
    assert cli.main(["firstrade-batches"]) == 2
    monkeypatch.setattr(config, "load", real_load)
    load(FIRSTRADE_DRIVE_FOLDER=FOLDER)
    for result, code in [([], 0), (["drive_listing"], 1), (firstrade_batches.AlreadyRunning("x"), 3),
                         (firstrade_batches.FirstradeDisabled("x"), 1), (RuntimeError("private text"), 1)]:
        fake(result)
        assert cli.main(["firstrade-batches"]) == code
    captured = capsys.readouterr()
    assert "private text" not in captured.err + captured.out
    fake([])
    assert cli.main(["firstrade-batches", "--unlatch"]) == 0
    assert json.loads(capsys.readouterr().out)["unlatch"] is True


def test_cli_sends_the_bearer_token(tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("job-test-token\n")
    cfg = config.load({"STATEMENT_STATE_DIR": str(tmp_path / "s"), "FIRSTRADE_DRIVE_FOLDER": FOLDER,
                       "STATEMENT_PORTFOLIO_TOKEN_FILE": str(token)})
    monkeypatch.setattr(config, "load", lambda env=None: cfg)
    seen = {}
    monkeypatch.setattr(firstrade_batches, "run", lambda c, *, portfolio_http, **kw: seen.update(
        auth=portfolio_http.headers["Authorization"], base=str(portfolio_http.base_url)) or {"codes": []})
    assert cli.main(["firstrade-batches"]) == 0
    assert seen == {"auth": "Bearer job-test-token", "base": "http://127.0.0.1:8001"}


def test_config_paths_are_unset_by_default_and_stripped():
    cfg = config.load({"FIRSTRADE_DRIVE_FOLDER": " "})
    assert (cfg.firstrade_folder, cfg.firstrade_mail_days_file) == (None, None)
    cfg = config.load({"FIRSTRADE_DRIVE_FOLDER": "/a/b/", "FIRSTRADE_MAIL_DAYS_FILE": "/a/days.json"})
    assert (cfg.firstrade_folder, cfg.firstrade_mail_days_file) == ("a/b", "a/days.json")


def test_units_run_the_job():
    service = (STATEMENT_UNITS / "homehub-portfolio-firstrade.service").read_text(encoding="utf-8")
    timer = (STATEMENT_UNITS / "homehub-portfolio-firstrade.timer").read_text(encoding="utf-8")
    assert "-m worker firstrade-batches\n" in service and "UMask=0077" in service and "Type=oneshot" in service
    assert "OnCalendar=*-*-* 07..23:00/30:00 Asia/Taipei" in timer and "Unit=homehub-portfolio-firstrade.service" in timer
