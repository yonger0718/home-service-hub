"""``python -m app.cli.import_batches`` and the retention job. Invented data only."""

import re
from contextlib import nullcontext
from datetime import timedelta

import pytest

from app.cli import import_batches
from app.models.import_batch import BrokerImportBatch
from app.models.portfolio import Transaction
from app.services import import_batch_service as service
from app.services import scheduler
from tests.import_batch_helpers import NOW, UNSUPPORTED, add_rates, buy, csv, deposit, import_directly, ledger_counts


@pytest.fixture()
def run(db_session, monkeypatch, capsys):
    monkeypatch.setattr(db_session, "close", lambda: None)

    def call(*argv):
        code = import_batches.main([str(a) for a in argv], db_factory=lambda: db_session, now=NOW)
        captured = capsys.readouterr()
        output = captured.out + captured.err
        for private in ("ZZZT", "YYYT", "INVENTED", "invented", "11.00", "70.00"):
            assert private not in output
        return code, output

    return call


@pytest.fixture()
def file(tmp_path):
    def write(*lines):
        path = tmp_path / "invented.csv"
        path.write_bytes(csv(*lines))
        return path

    return write


def _printed(output, name):
    return re.search(rf"^{name}=(\w+)$", output, re.MULTILINE).group(1)


def test_the_whole_way_from_a_file_to_an_undo(run, file, db_session):
    add_rates(db_session)
    code, output = run("preview", file(buy(), deposit(), UNSUPPORTED, buy("2026/3/10")))
    batch_id = db_session.query(BrokerImportBatch).one().id
    assert code == 0
    assert f"batch {batch_id} waiting: new=2 duplicate=0 held=1 flagged=1 error=0" in output
    assert "row 3: flagged - 2026-03-03 unsupported_row" in output
    assert ledger_counts(db_session) == (0, 0)
    assert run("show", batch_id)[1].endswith(output.split("\n", 1)[1])

    code, output = run(
        "confirm", batch_id, "--file-sha256", _printed(output, "file_sha256"),
        "--preview-digest", _printed(output, "preview_digest"),
    )
    assert code == 0
    assert "2 row(s) written" in output and "recalculate from: 2026-03-02 (not started)" in output
    assert "closes missing: 7 for 1 symbol(s), 2026-03-02..2026-03-10 (not fetched)" in output
    assert f"batch {batch_id} confirmed" in run("list", "--state", "confirmed")[1]

    code, output = run("undo", batch_id)
    assert code == 0 and "2 row(s) (1 trade(s), 1 cash flow(s)) would be removed" in output
    assert ledger_counts(db_session) == (1, 1)
    code, output = run("undo", batch_id, "--confirm", _printed(output, "confirm"))
    assert code == 0 and "removed from the ledger" in output
    assert ledger_counts(db_session) == (0, 0)


def test_an_edited_row_stops_the_undo(run, file, db_session):
    add_rates(db_session)
    _, output = run("preview", file(buy()))
    run("confirm", 1, "--file-sha256", _printed(output, "file_sha256"), "--preview-digest", _printed(output, "preview_digest"))
    value = _printed(run("undo", 1)[1], "confirm")
    db_session.query(Transaction).one().quantity = 5
    db_session.commit()
    code, output = run("undo", 1, "--confirm", value)
    assert (code, output.startswith("error: row_changed")) == (1, True)
    assert ledger_counts(db_session) == (1, 0)


def test_a_changed_preview_is_printed_again(run, file, db_session):
    add_rates(db_session)
    _, output = run("preview", file(buy(), buy(symbol="YYYT")))
    import_directly(db_session, buy())
    old = _printed(output, "preview_digest")
    code, output = run("confirm", 1, "--file-sha256", _printed(output, "file_sha256"), "--preview-digest", old)
    assert code == 1 and "error: preview_changed" in output and "new=1 duplicate=1" in output
    assert _printed(output, "preview_digest") != old


def test_reject_list_and_refusals(run, file, tmp_path):
    assert run("list") == (0, "no batches\n")
    run("preview", file(buy()))
    assert "batch 1 rejected" in run("reject", 1)[1]
    assert run("show", 9)[0] == 1
    assert run("preview", tmp_path / "missing.csv")[0] == 2
    other = tmp_path / "other.csv"
    other.write_text("a,b\n1,2\n")
    assert "not_firstrade" in run("preview", other)[1]


def test_the_confirmation_needs_both_values(run):
    for argv in (["confirm", 1], ["confirm", 1, "--file-sha256", "0"], ["confirm", 1, "--preview-digest", "0"]):
        with pytest.raises(SystemExit):
            run(*argv)


def test_the_retention_job_runs_daily_and_never_raises(db_session, monkeypatch, caplog):
    monkeypatch.delenv(service.RETENTION_ENV, raising=False)
    batch, _ = service.post_file(db_session, csv(buy()), None, now=NOW)
    service.reject(db_session, batch.id, now=NOW)
    monkeypatch.setattr(service, "_now", lambda: NOW + timedelta(days=31))
    session_factory = lambda: nullcontext(db_session)  # noqa: E731

    assert scheduler.run_import_batch_retention(session_factory) == {"status": "ok", "purged": 1}
    monkeypatch.setenv(service.RETENTION_ENV, "soon")
    assert scheduler.run_import_batch_retention(session_factory) == {"status": "failed", "error": "ValueError"}
    assert "import_batch.purge_failed error=ValueError" in caplog.text

    job = scheduler.build_scheduler(session_factory).get_job("import_batch_retention")
    assert str(job.trigger) == "cron[hour='3', minute='30']"
