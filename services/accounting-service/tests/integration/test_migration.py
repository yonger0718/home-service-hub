from datetime import date
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.models import SettlementBooking

LEGACY_TABLES = (
    "categories",
    "credit_cards",
    "installments",
    "payment_methods",
    "subscriptions",
    "transactions",
)
LEDGER_TABLES = (
    "account", "account_group", "category", "counterparty", "entry_group", "entry_reward_rule", "fx_rate",
    "import_run", "ledger_entry", "schedule_definition", "schedule_instance", "preference", "project", "reward_rule",
)
PHASE_1_HEAD = "5d2e7c9a1b3f"
PHASE_2A_HEAD = "7b1e4a2c9d05"
SCHEDULES_HEAD = "c4e8b2f1a7d3"
RECONCILE_HEAD = "d1f3a7c2e9b4"
DIRTY_BARRIER_HEAD = "e2a9c4d1b7f0"
R1B_HEAD = "f3b1d2c4a9e7"
OWNER_RULES_HEAD = "a7c3e1d9b2f4"
ACCOUNT_LOGO_HEAD = "b8d4f2a1c6e3"
AUTO_PAY_HEAD = "c4a7e2d9f1b3"
SETTLEMENT_HEAD = "d5e1f7a3b9c2"
REPORTS_HEAD = "c7a2e9f4b1d8"
ACCOUNT_LOGO_IMAGE_HEAD = "e9b1c3d7a5f2"
REWARD_ACCRUAL_HEAD = "a3d9e5c1f7b2"
EINVOICE_HEAD = "b6e2c8f4a9d1"
CASH_EQUIVALENT_HEAD = "c4e8a1d7b3f9"
DEBT_EVENT_HEAD = "d2f6a8c4e1b7"
UNIT_REWARD_HEAD = "f4c2b9e8a1d3"
BUDGET_IDENTITY_HEAD = "a9d4e7c2b5f1"
EXCLUDED_CATEGORIES_HEAD = "c8e3f1a7b4d2"
CARD_FEED_HEAD = "e6a2c9d4f1b8"
BALANCE_ALERT_HEAD = "f7b3d1a9c2e5"
PINS_HEAD = "a1c5e9d3b7f4"
CARD_FEED_MATCH_HEAD = "b2d7f4e9c1a6"
CARD_FEED_ACTIONS_HEAD = "c3e8a5f1d2b7"
CARD_FEED_HANDOVER_HEAD = "d4f9b2e6a1c8"


def _schema(url) -> dict:
    engine = create_engine(url)
    try:
        inspector = inspect(engine)
        tables = sorted(inspector.get_table_names())
        schema: dict = {"tables": tables}
        for table in tables:
            if table == "alembic_version":
                continue
            schema[table] = {
                "columns": sorted(
                    (c["name"], str(c["type"]), c["nullable"], str(c.get("default")))
                    for c in inspector.get_columns(table)
                ),
                "pk": inspector.get_pk_constraint(table)["constrained_columns"],
                "fks": sorted(
                    (tuple(fk["constrained_columns"]), fk["referred_table"], tuple(fk["referred_columns"]))
                    for fk in inspector.get_foreign_keys(table)
                ),
                "indexes": sorted(
                    (i["name"], tuple(i["column_names"]), bool(i["unique"]))
                    for i in inspector.get_indexes(table)
                ),
                "uniques": sorted(tuple(u["column_names"]) for u in inspector.get_unique_constraints(table)),
            }
        return schema
    finally:
        engine.dispose()


def _version(url) -> str:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    finally:
        engine.dispose()


def test_upgrade_replaces_legacy_tables_with_ledger_tables(database_factory, alembic_config):
    url = database_factory()
    command.upgrade(alembic_config(url), "head")

    tables = set(_schema(url)["tables"])
    assert set(LEDGER_TABLES) <= tables
    assert not (set(LEGACY_TABLES) & tables)


def test_upgrade_aborts_when_a_legacy_table_has_rows(database_factory, alembic_config):
    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, "8a4c4f9b2d1b")
    engine = create_engine(url)
    with engine.begin() as conn:
        category_id = conn.execute(
            text("INSERT INTO categories (name) VALUES ('legacy') RETURNING id")
        ).scalar_one()
        conn.execute(
            text("INSERT INTO transactions (category_id, item) VALUES (:c, 'legacy row')"),
            {"c": category_id},
        )
    engine.dispose()
    before = _schema(url)

    with pytest.raises(RuntimeError, match="transactions, categories"):
        command.upgrade(config, "head")

    assert _schema(url) == before
    assert _version(url) == "8a4c4f9b2d1b"


def test_downgrade_restores_revision_8a4c4f9b2d1b_schema(database_factory, alembic_config):
    reference_url = database_factory()
    command.upgrade(alembic_config(reference_url), "8a4c4f9b2d1b")

    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, "head")
    command.downgrade(config, "8a4c4f9b2d1b")

    assert _version(url) == "8a4c4f9b2d1b"
    assert _schema(url) == _schema(reference_url)


def test_upgrade_holds_legacy_table_locks_before_the_emptiness_check(database_factory, alembic_config, monkeypatch):
    """A legacy writer must not be able to slip a row in between the empty check and DROP TABLE."""
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy.exc import OperationalError

    url = database_factory()
    command.upgrade(alembic_config(url), "8a4c4f9b2d1b")

    path = next(Path(__file__).parents[2].joinpath("alembic/versions").glob("5d2e7c9a1b3f_*.py"))
    spec = importlib.util.spec_from_file_location("moze_ledger_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = create_engine(url)
    writer_engine = create_engine(url)
    outcome: dict = {}
    real_check = migration._assert_legacy_tables_empty

    def check_with_concurrent_writer(connection):
        with writer_engine.connect() as writer:
            writer.execute(text("SET lock_timeout = '500ms'"))
            try:
                writer.execute(text("INSERT INTO categories (name) VALUES ('racer')"))
                outcome["blocked"] = False
            except OperationalError as exc:
                outcome["blocked"] = "lock timeout" in str(exc)
        real_check(connection)

    monkeypatch.setattr(migration, "_assert_legacy_tables_empty", check_with_concurrent_writer)
    try:
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
        assert outcome["blocked"] is True
    finally:
        engine.dispose()
        writer_engine.dispose()


def _models_schema(url) -> dict:
    """Schema built by Base.metadata.create_all (plus the sequence the models reference)."""
    from app.database import Base

    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE SEQUENCE ledger_entry_seq_seq AS BIGINT"))
        Base.metadata.create_all(engine)
    finally:
        engine.dispose()
    schema = _schema(url)
    schema["tables"] = [t for t in schema["tables"] if t != "alembic_version"]
    return schema


def _phase_1_rows(url) -> None:
    engine = create_engine(url)
    with engine.begin() as conn:
        account_id = conn.execute(
            text("INSERT INTO account (name, currency) VALUES ('錢包', 'TWD') RETURNING id")
        ).scalar_one()
        for day, counterparty in ((1, "Alan"), (2, "Alan"), (3, "Alan"), (4, "Bob"), (5, None)):
            conn.execute(
                text(
                    "INSERT INTO ledger_entry (account_id, kind, amount, currency, entry_date, counterparty, source) "
                    "VALUES (:a, 'receivable', -100, 'TWD', :d, :c, 'moze_import')"
                ),
                {"a": account_id, "d": f"2026-09-0{day}", "c": counterparty},
            )
    engine.dispose()


def test_head_schema_matches_the_models(database_factory, alembic_config):
    migrated = database_factory()
    command.upgrade(alembic_config(migrated), "head")
    schema = _schema(migrated)
    schema["tables"] = [t for t in schema["tables"] if t != "alembic_version"]

    assert schema == _models_schema(database_factory())


def test_upgrade_backfills_posted_date_and_links_counterparties(database_factory, alembic_config):
    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, PHASE_1_HEAD)
    _phase_1_rows(url)

    command.upgrade(config, "head")

    engine = create_engine(url)
    with engine.connect() as conn:
        counterparties = dict(conn.execute(text("SELECT name, id FROM counterparty")).all())
        links = conn.execute(
            text("SELECT counterparty_id, count(*) FROM ledger_entry GROUP BY counterparty_id")
        ).all()
        mismatched = conn.execute(text("SELECT count(*) FROM ledger_entry WHERE posted_date <> entry_date")).scalar_one()
    engine.dispose()
    assert sorted(counterparties) == ["Alan", "Bob"]
    assert sorted(links, key=lambda row: (row[0] is None, row[0])) == sorted(
        [(counterparties["Alan"], 3), (counterparties["Bob"], 1), (None, 1)],
        key=lambda row: (row[0] is None, row[0]),
    )
    assert mismatched == 0


def test_upgrade_backfills_is_settlement_for_phase_1_collections(database_factory, alembic_config):
    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, PHASE_1_HEAD)
    engine = create_engine(url)
    with engine.begin() as conn:
        account_id = conn.execute(
            text("INSERT INTO account (name, currency) VALUES ('錢包', 'TWD') RETURNING id")
        ).scalar_one()
        # Phase 1 CSV rows: 借出 (-420), 收款 (+200), 借入 (+300), 還款 (-100), an expense.
        for kind, amount in (("receivable", -420), ("receivable", 200), ("payable", 300), ("payable", -100), ("expense", -60)):
            conn.execute(
                text(
                    "INSERT INTO ledger_entry (account_id, kind, amount, currency, entry_date, source) "
                    "VALUES (:a, :k, :m, 'TWD', '2026-09-01', 'moze_import')"
                ),
                {"a": account_id, "k": kind, "m": amount},
            )
    engine.dispose()

    command.upgrade(config, "head")

    engine = create_engine(url)
    with engine.connect() as conn:
        flags = conn.execute(
            text("SELECT kind::text, amount::int, is_settlement FROM ledger_entry ORDER BY id")
        ).all()
    with pytest.raises(IntegrityError, match="ck_ledger_entry_settlement_sign"), engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO ledger_entry (account_id, kind, amount, currency, entry_date, source) "
                "VALUES (:a, 'receivable', 50, 'TWD', '2026-09-02', 'manual')"
            ),
            {"a": account_id},
        )
    engine.dispose()
    assert flags == [
        ("receivable", -420, False), ("receivable", 200, True), ("payable", 300, False),
        ("payable", -100, True), ("expense", -60, False),
    ]


def test_downgrade_restores_phase_1_schema_and_counterparty_text(database_factory, alembic_config):
    reference = database_factory()
    command.upgrade(alembic_config(reference), PHASE_1_HEAD)

    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, PHASE_1_HEAD)
    _phase_1_rows(url)
    command.upgrade(config, "head")
    command.downgrade(config, PHASE_1_HEAD)

    assert _version(url) == PHASE_1_HEAD
    assert _schema(url) == _schema(reference)
    engine = create_engine(url)
    with engine.connect() as conn:
        restored = conn.execute(
            text("SELECT counterparty, count(*) FROM ledger_entry GROUP BY counterparty ORDER BY counterparty")
        ).all()
        sources = conn.execute(
            text("SELECT enum_range(NULL::entry_source)::text, enum_range(NULL::fx_source)::text")
        ).one()
    engine.dispose()
    assert restored == [("Alan", 3), ("Bob", 1), (None, 1)]
    assert sources == ("{moze_import,manual,hermes}", "{fx_api,moze_backup}")


def test_downgrade_refuses_when_phase_2a_data_exists(database_factory, alembic_config):
    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, "head")
    engine = create_engine(url)
    with engine.begin() as conn:
        account_id = conn.execute(
            text("INSERT INTO account (name, currency) VALUES ('錢包', 'TWD') RETURNING id")
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO ledger_entry (account_id, kind, amount, currency, entry_date, posted_date, source) "
                "VALUES (:a, 'reward', 30, 'TWD', '2026-10-01', '2026-11-05', 'manual')"
            ),
            {"a": account_id},
        )
        conn.execute(text("INSERT INTO account_group (name) VALUES ('信用卡')"))
    engine.dispose()

    with pytest.raises(RuntimeError) as excinfo:
        command.downgrade(config, PHASE_1_HEAD)

    message = str(excinfo.value)
    assert "1 ledger_entry rows with source = manual" in message
    assert "1 ledger_entry rows whose posted_date differs from entry_date" in message
    assert "1 account_group rows" in message
    assert _version(url) == CARD_FEED_HANDOVER_HEAD


def test_downgrade_refusal_names_every_blocker(database_factory, alembic_config):
    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, "head")
    engine = create_engine(url)
    with engine.begin() as conn:
        account_id = conn.execute(
            text("INSERT INTO account (name, currency) VALUES ('錢包', 'TWD') RETURNING id")
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO ledger_entry (account_id, kind, amount, currency, entry_date, source) "
                "VALUES (:a, 'expense', -60, 'TWD', '2026-09-01', 'moze_backup')"
            ),
            {"a": account_id},
        )
        conn.execute(
            text(
                "INSERT INTO reward_rule (account_id, name, method, rate, posting) "
                "VALUES (:a, '國內 1%', 'percent', 1, 'after_window')"
            ),
            {"a": account_id},
        )
    engine.dispose()

    with pytest.raises(RuntimeError) as excinfo:
        command.downgrade(config, PHASE_1_HEAD)

    message = str(excinfo.value)
    assert message.startswith("refusing to downgrade 7b1e4a2c9d05: phase 1 cannot hold ")
    assert "1 ledger_entry rows with source = moze_backup" in message
    assert "1 reward_rule rows" in message
    assert "source = manual" not in message
    assert _version(url) == CARD_FEED_HANDOVER_HEAD


def test_self_referencing_entry_links_are_indexed(pg_engine):
    """Every ledger_entry delete runs FK actions on these columns; without an index each one scans the table."""
    indexes = {i["name"]: tuple(i["column_names"]) for i in inspect(pg_engine).get_indexes("ledger_entry")}
    assert indexes["ix_ledger_entry_refunds_entry_id"] == ("refunds_entry_id",)
    assert indexes["ix_ledger_entry_parent_entry_id"] == ("parent_entry_id",)


def _insert_schedule_rows(url, *, acted_by: str | None, schedule_entry: bool) -> None:
    engine = create_engine(url)
    with engine.begin() as conn:
        account_id = conn.execute(
            text("INSERT INTO account (name, currency) VALUES ('錢包', 'TWD') RETURNING id")
        ).scalar_one()
        definition_id = conn.execute(
            text(
                "INSERT INTO schedule_definition (kind, name, template, interval_unit, anchor_date, auto_post_from) "
                "VALUES ('recurring', 'Netflix', '{\"lines\": []}', 'month', '2026-10-22', '2026-10-03') RETURNING id"
            )
        ).scalar_one()
        entry_ids = "[]"
        if schedule_entry:
            entry_id = conn.execute(
                text(
                    "INSERT INTO ledger_entry (account_id, kind, amount, currency, entry_date, posted_date, source) "
                    "VALUES (:a, 'expense', -390, 'TWD', '2026-10-22', '2026-10-22', 'schedule') RETURNING id"
                ),
                {"a": account_id},
            ).scalar_one()
            entry_ids = f"[{entry_id}]"
        if acted_by is None:
            conn.execute(
                text(
                    "INSERT INTO schedule_instance (definition_id, seq, rule_date, due_date) "
                    "VALUES (:d, 1, '2026-10-22', '2026-10-22')"
                ),
                {"d": definition_id},
            )
        else:
            conn.execute(
                text(
                    "INSERT INTO schedule_instance (definition_id, seq, rule_date, due_date, status, posted_entry_ids, "
                    "acted_at, acted_by) VALUES (:d, 1, '2026-10-22', '2026-10-22', 'posted', CAST(:ids AS jsonb), "
                    "now(), CAST(:by AS schedule_actor))"
                ),
                {"d": definition_id, "ids": entry_ids if entry_ids != "[]" else "[999]", "by": acted_by},
            )
    engine.dispose()


def test_upgrade_adds_schedule_source_and_tables_and_drops_moze_schedule(database_factory, alembic_config):
    url = database_factory()
    command.upgrade(alembic_config(url), "head")
    engine = create_engine(url)
    try:
        tables = set(inspect(engine).get_table_names())
        definition_columns = {column["name"]: column for column in inspect(engine).get_columns("schedule_definition")}
        with engine.connect() as conn:
            sources = conn.execute(text("SELECT unnest(enum_range(NULL::entry_source))::text")).scalars().all()
            kinds = conn.execute(text("SELECT count(*) FROM pg_type WHERE typname = 'moze_schedule_kind'")).scalar_one()
    finally:
        engine.dispose()
    assert {"schedule_definition", "schedule_instance"} <= tables
    owner_edited = definition_columns["template_owner_edited"]  # proposal decision 24
    assert (owner_edited["nullable"], owner_edited["default"]) == (False, "false")
    assert "moze_schedule" not in tables
    assert "schedule" in sources
    assert kinds == 0
    assert _version(url) == CARD_FEED_HANDOVER_HEAD


def test_downgrade_recreates_an_empty_moze_schedule(database_factory, alembic_config):
    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, "head")
    _insert_schedule_rows(url, acted_by=None, schedule_entry=False)  # a pending period only: nothing HomeHub posted
    command.downgrade(config, PHASE_2A_HEAD)
    engine = create_engine(url)
    try:
        tables = set(inspect(engine).get_table_names())
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT count(*) FROM moze_schedule")).scalar_one()
            sources = conn.execute(text("SELECT unnest(enum_range(NULL::entry_source))::text")).scalars().all()
    finally:
        engine.dispose()
    assert "moze_schedule" in tables and rows == 0
    assert not {"schedule_definition", "schedule_instance"} & tables
    assert "schedule" not in sources
    assert _version(url) == PHASE_2A_HEAD


def test_downgrade_refuses_while_homehub_posted_data_exists(database_factory, alembic_config):
    url = database_factory()
    config = alembic_config(url)
    command.upgrade(config, "head")
    _insert_schedule_rows(url, acted_by="auto", schedule_entry=True)

    with pytest.raises(RuntimeError) as excinfo:
        command.downgrade(config, PHASE_2A_HEAD)

    message = str(excinfo.value)
    assert message.startswith("refusing to downgrade c4e8b2f1a7d3: ")
    assert "1 ledger_entry rows with source = schedule" in message
    assert "1 schedule instances posted or skipped by HomeHub (acted_by auto or owner)" in message
    assert _version(url) == CARD_FEED_HANDOVER_HEAD


def test_reconcile_downgrade_refuses_with_statement_rows(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO account (name, currency) VALUES ('A', 'TWD')"))
        conn.execute(text("INSERT INTO ingest_run (trigger, principal) VALUES ('timer', 'worker')"))
    engine.dispose()
    with pytest.raises(RuntimeError, match="refusing to downgrade d1f3a7c2e9b4: 1 ingest runs"):
        command.downgrade(cfg, SCHEDULES_HEAD)
    assert _version(url) == CARD_FEED_HANDOVER_HEAD


def test_reconcile_downgrade_refuses_with_a_manual_statement_and_no_run(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    with engine.begin() as conn:
        account_id = conn.execute(
            text("INSERT INTO account (name, currency) VALUES ('A', 'TWD') RETURNING id")
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO account_statement (account_id, kind, currency, period_start, period_end, "
                "statement_total, origin, mode) "
                "VALUES (:a, 'card', 'TWD', '2026-09-01', '2026-09-30', 100, 'manual', 'historical')"
            ),
            {"a": account_id},
        )
    engine.dispose()
    with pytest.raises(RuntimeError) as excinfo:
        command.downgrade(cfg, SCHEDULES_HEAD)
    assert str(excinfo.value) == "refusing to downgrade d1f3a7c2e9b4: 1 statements"
    assert _version(url) == CARD_FEED_HANDOVER_HEAD


@pytest.mark.parametrize(
    ("sql", "label"),
    [
        (
            "INSERT INTO ledger_entry (account_id, kind, amount, currency, entry_date, posted_date, source) "
            "VALUES (:a, 'expense', -10, 'TWD', '2026-10-01', '2026-10-01', 'statement')",
            "1 statement-created entries",
        ),
        ("UPDATE account SET statement_live_from = '2026-10-01' WHERE id = :a", "1 accounts with statement settings"),
        ("INSERT INTO reconciliation_settings (version) VALUES (2)", "1 settings changed"),
    ],
    ids=["statement_entry", "account_statement_settings", "settings_changed"],
)
def test_reconcile_downgrade_refusal_names_each_guard(database_factory, alembic_config, sql, label):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    with engine.begin() as conn:
        account_id = conn.execute(
            text("INSERT INTO account (name, currency) VALUES ('A', 'TWD') RETURNING id")
        ).scalar_one()
        conn.execute(text(sql), {"a": account_id})
    engine.dispose()
    with pytest.raises(RuntimeError) as excinfo:
        command.downgrade(cfg, SCHEDULES_HEAD)
    assert str(excinfo.value) == f"refusing to downgrade d1f3a7c2e9b4: {label}"
    assert _version(url) == CARD_FEED_HANDOVER_HEAD


def test_reconcile_downgrade_passes_a_never_saved_settings_row(database_factory, alembic_config):
    """Only a saved row (version bumped past 1) counts as changed settings; a row holding the default switch does not."""
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO reconciliation_settings (data) VALUES ('{\"dirty_enabled\": false}')"))
    engine.dispose()
    command.downgrade(cfg, SCHEDULES_HEAD)
    assert _version(url) == SCHEDULES_HEAD


def test_reconcile_head_has_exact_fk_actions_predicates_and_triggers(pg_engine):
    """_schema() compares neither FK ON DELETE actions, index predicates nor triggers: check them on the migrated DB."""
    with pg_engine.connect() as conn:
        named_fks = dict(
            conn.execute(
                text(
                    "SELECT conname, confdeltype FROM pg_constraint WHERE contype = 'f' AND conname IN "
                    "('fk_account_statement_current_revision', 'fk_statement_event_first_line', "
                    "'fk_statement_event_current_line')"
                )
            ).all()
        )
        coverage_fks = dict(
            conn.execute(
                text(
                    "SELECT a.attname, c.confdeltype FROM pg_constraint c "
                    "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
                    "WHERE c.contype = 'f' AND c.conrelid = 'statement_coverage'::regclass "
                    "AND c.confrelid IN ('ledger_entry'::regclass, 'entry_group'::regclass)"
                )
            ).all()
        )
        indexdefs = dict(
            conn.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE indexname IN "
                    "('ux_statement_coverage_active_entry', 'ux_reconciliation_action_effect')"
                )
            ).all()
        )
        triggers = dict(
            conn.execute(
                text(
                    "SELECT tgname, tgisinternal FROM pg_trigger WHERE tgname IN "
                    "('trg_ledger_entry_reconciliation_dirty', 'trg_entry_group_reconciliation_dirty', "
                    "'trg_account_reconciliation_dirty')"
                )
            ).all()
        )

    assert named_fks == {
        "fk_account_statement_current_revision": "r",
        "fk_statement_event_first_line": "r",
        "fk_statement_event_current_line": "n",
    }
    assert coverage_fks == {"entry_id": "n", "group_id": "n"}
    coverage = indexdefs["ux_statement_coverage_active_entry"]
    assert coverage.startswith("CREATE UNIQUE INDEX") and "(entry_id)" in coverage
    assert "status = 'active'" in coverage and "entry_id IS NOT NULL" in coverage
    effect = indexdefs["ux_reconciliation_action_effect"]
    assert effect.startswith("CREATE UNIQUE INDEX") and "(event_id, action, effect_slot)" in effect
    assert "status = 'applied'" in effect
    assert triggers == {
        "trg_ledger_entry_reconciliation_dirty": False,
        "trg_entry_group_reconciliation_dirty": False,
        "trg_account_reconciliation_dirty": False,
    }


def _function_defs(url) -> dict[str, str]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return dict(conn.execute(text(
                "SELECT proname, pg_get_functiondef(oid) FROM pg_proc WHERE proname IN "
                "('reconciliation_dirty_entry', 'reconciliation_dirty_group', 'reconciliation_dirty_account')")).all())
    finally:
        engine.dispose()


def test_dirty_barrier_upgrade_adds_and_downgrade_removes_the_shared_lock(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    defs = _function_defs(url)
    assert len(defs) == 3 and all("pg_advisory_xact_lock_shared(1145655892)" in body for body in defs.values())

    command.downgrade(cfg, RECONCILE_HEAD)
    assert _version(url) == RECONCILE_HEAD
    defs = _function_defs(url)
    assert len(defs) == 3 and not any("pg_advisory" in body for body in defs.values())
    triggers = create_engine(url)
    try:
        with triggers.connect() as conn:
            count = "SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'trg_%_reconciliation_dirty'"
            assert conn.execute(text(count)).scalar_one() == 3
    finally:
        triggers.dispose()

    command.upgrade(cfg, "head")
    assert all("pg_advisory_xact_lock_shared(1145655892)" in body for body in _function_defs(url).values())


def _event_columns(url) -> set[str]:
    engine = create_engine(url)
    try:
        return {c["name"] for c in inspect(engine).get_columns("statement_event")}
    finally:
        engine.dispose()


def test_statement_event_flag_round_trip(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD and "flag" in _event_columns(url)

    command.downgrade(cfg, DIRTY_BARRIER_HEAD)
    assert _version(url) == DIRTY_BARRIER_HEAD and "flag" not in _event_columns(url)

    command.upgrade(cfg, "head")
    assert "flag" in _event_columns(url)


def _owner_rule_table(url) -> tuple[bool, list[dict]]:
    engine = create_engine(url)
    try:
        inspector = inspect(engine)
        present = "reconciliation_owner_rule" in inspector.get_table_names()
        return present, inspector.get_indexes("reconciliation_owner_rule") if present else []
    finally:
        engine.dispose()


def test_owner_rules_round_trip(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    present, indexes = _owner_rule_table(url)
    assert present
    key = [i for i in indexes if i["name"] == "uq_reconciliation_owner_rule_key"]
    assert len(key) == 1 and key[0]["unique"]

    command.downgrade(cfg, R1B_HEAD)
    assert _version(url) == R1B_HEAD and _owner_rule_table(url)[0] is False

    command.upgrade(cfg, "head")
    assert _owner_rule_table(url)[0] is True


def _account_logo_column(url) -> dict | None:
    engine = create_engine(url)
    try:
        columns = inspect(engine).get_columns("account")
        return next((c for c in columns if c["name"] == "logo"), None)
    finally:
        engine.dispose()


def _table_present(url, name) -> bool:
    engine = create_engine(url)
    try:
        return inspect(engine).has_table(name)
    finally:
        engine.dispose()


def _column(url, table, name) -> dict | None:
    engine = create_engine(url)
    try:
        return next((c for c in inspect(engine).get_columns(table) if c["name"] == name), None)
    finally:
        engine.dispose()


def test_reports_round_trip(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert _table_present(url, "budget") and _table_present(url, "saved_report")
    assert _column(url, "project", "exclude_from_reports")["nullable"] is False
    command.downgrade(cfg, SETTLEMENT_HEAD)
    assert _version(url) == SETTLEMENT_HEAD
    assert not _table_present(url, "budget") and not _table_present(url, "saved_report")
    assert _column(url, "project", "exclude_from_reports") is None
    command.upgrade(cfg, "head")


def test_account_logo_round_trip(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    column = _account_logo_column(url)
    assert column is not None
    assert column["type"].length == 32 and column["nullable"] is True

    command.downgrade(cfg, OWNER_RULES_HEAD)
    assert _version(url) == OWNER_RULES_HEAD and _account_logo_column(url) is None

    command.upgrade(cfg, "head")
    assert _account_logo_column(url) is not None


def test_statement_auto_pay_round_trip(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    schema = _schema(url)
    assert "statement_auto_pay" in schema["tables"]
    assert any(name == "ex_statement_auto_pay_card_window" for name, _, _ in schema["statement_auto_pay"]["indexes"])

    command.downgrade(cfg, ACCOUNT_LOGO_HEAD)
    assert _version(url) == ACCOUNT_LOGO_HEAD and "statement_auto_pay" not in _schema(url)["tables"]

    command.upgrade(cfg, "head")
    assert "statement_auto_pay" in _schema(url)["tables"]


def test_settlement_booking_round_trip(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    try:
        insp = inspect(engine)
        assert {"settlement_source", "valuation_source"} <= {c["name"] for c in insp.get_columns("account")}
        assert "settlement_booking_id" not in {c["name"] for c in insp.get_columns("ledger_entry")}
        idx = {i["name"]: i for i in insp.get_indexes("settlement_booking")}
        assert idx["ux_settlement_booking_fingerprint_booked"]["unique"] and idx["ux_settlement_booking_day_booked"]["unique"]
        uniques = {tuple(u["column_names"]) for u in insp.get_unique_constraints("settlement_booking_item")}
        assert ("source", "source_id") in uniques
        with engine.connect() as conn:
            kinds = conn.execute(text("select unnest(enum_range(null::case_kind))::text")).scalars().all()
        assert {"settlement", "dividend"} <= set(kinds)
    finally:
        engine.dispose()
    command.downgrade(cfg, AUTO_PAY_HEAD)
    assert "settlement_booking" not in _schema(url)["tables"] and _version(url) == AUTO_PAY_HEAD
    command.upgrade(cfg, "head")
    assert "settlement_booking_item" in _schema(url)["tables"]


def _booking(account_id, fingerprint, status="booked", **kw):
    return SettlementBooking(kind="settlement", origin="stand_in", account_id=account_id, source="portfolio:cathay",
                             fingerprint=fingerprint, trade_date=date(2026, 9, 10),
                             settlement_date=kw.get("settlement_date", date(2026, 9, 14)),
                             net_amount=Decimal("-12305"), facts={}, status=status)


def test_booked_rows_are_unique_per_fingerprint_and_day_but_retired_rows_are_not(seed, db_session):
    bank = seed.account("測試銀行")
    db_session.commit()
    db_session.add(_booking(bank.id, "cathay:2026-09-10:aa"))
    db_session.commit()
    db_session.add(_booking(bank.id, "cathay:2026-09-10:aa"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
    db_session.add(_booking(bank.id, "cathay:2026-09-10:bb"))  # same day, other fingerprint
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
    db_session.scalars(select(SettlementBooking)).one().status = "retired"
    db_session.commit()
    db_session.add(_booking(bank.id, "cathay:2026-09-10:aa"))  # the retired row no longer reserves
    db_session.commit()
    assert sorted(r.status for r in db_session.scalars(select(SettlementBooking))) == ["booked", "retired"]


def _foreign_key_ondelete(url, table) -> str | None:
    engine = create_engine(url)
    try:
        return inspect(engine).get_foreign_keys(table)[0]["options"].get("ondelete")
    finally:
        engine.dispose()


def test_account_logo_image_round_trip(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert _table_present(url, "account_logo_image")
    expected = {"account_id", "png", "sha256", "source_media_type", "source_bytes", "created_at", "updated_at"}
    assert {c for c in expected if _column(url, "account_logo_image", c) is not None} == expected
    assert _foreign_key_ondelete(url, "account_logo_image") == "CASCADE"
    for c in ("png", "sha256", "source_media_type", "source_bytes", "created_at", "updated_at"):
        assert _column(url, "account_logo_image", c)["nullable"] is False, c
    command.downgrade(cfg, REPORTS_HEAD)
    assert _version(url) == REPORTS_HEAD and not _table_present(url, "account_logo_image")
    command.upgrade(cfg, "head")


def _index_present(url, name) -> bool:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return conn.execute(text("SELECT 1 FROM pg_indexes WHERE indexname = :n"), {"n": name}).scalar() is not None
    finally:
        engine.dispose()


def test_reward_accrual_round_trip(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert _table_present(url, "reward_accrual")
    assert _index_present(url, "ux_ledger_entry_reward_source_rule")
    command.downgrade(cfg, ACCOUNT_LOGO_IMAGE_HEAD)
    assert _version(url) == ACCOUNT_LOGO_IMAGE_HEAD and not _table_present(url, "reward_accrual")
    assert not _index_present(url, "ux_ledger_entry_reward_source_rule")
    command.upgrade(cfg, "head")
    assert _table_present(url, "reward_accrual")


def _reward_rows(url, *, state: str, method: str = "percent", window: str = "statement_cycle") -> None:
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO account (id, name, currency, opening_balance) VALUES (101, '測試卡', 'TWD', 0)"))
            conn.execute(text(
                "INSERT INTO reward_rule (id, account_id, name, method, rate, unit_spend, \"window\", posting) "
                f"VALUES (301, 101, '測試規則', '{method}', 1, {100 if method == 'per_unit' else 'NULL'}, "
                f"'{window}', 'after_window')"))
            conn.execute(text(
                "INSERT INTO ledger_entry (id, account_id, kind, amount, currency, entry_date, source) "
                "VALUES (1, 101, 'expense', -100, 'TWD', '2026-10-01', 'manual')"))
            conn.execute(text(
                "INSERT INTO reward_accrual (source_entry_id, rule_id, window_start, window_end, estimate, amount, "
                f"state) VALUES (1, 301, '2026-10-01', '2026-10-31', 1, 1, '{state}')"))
    finally:
        engine.dispose()


@pytest.mark.parametrize(("rows", "blockers"), [
    (dict(state="posted"), "1 frozen reward accruals"),
    (dict(state="estimated", method="per_unit"), "1 per_unit reward rules"),
    (dict(state="estimated", window="calendar_month"), "1 calendar_month reward rules"),
    (dict(state="bank_confirmed", method="per_unit", window="calendar_month"),
     "1 frozen reward accruals; 1 per_unit reward rules; 1 calendar_month reward rules"),
], ids=["frozen", "per_unit", "calendar_month", "all"])
def test_reward_accrual_downgrade_refuses_lossy_data(database_factory, alembic_config, rows, blockers):
    """#297 M8: dropping reward_accrual would turn posted engine rows into MOZE-looking rows, and the old schema has
    no unit_spend / calendar_month: the downgrade refuses and names every blocker."""
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    _reward_rows(url, **rows)

    with pytest.raises(RuntimeError) as excinfo:
        command.downgrade(cfg, ACCOUNT_LOGO_IMAGE_HEAD)

    assert str(excinfo.value) == f"refusing to downgrade a3d9e5c1f7b2: {blockers}"
    assert _table_present(url, "reward_accrual")


def test_reward_accrual_downgrade_drops_estimated_accruals(database_factory, alembic_config):
    """Estimated accruals are derivable from the links: they do not block the downgrade."""
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    _reward_rows(url, state="estimated")
    command.downgrade(cfg, ACCOUNT_LOGO_IMAGE_HEAD)
    assert _version(url) == ACCOUNT_LOGO_IMAGE_HEAD and not _table_present(url, "reward_accrual")


def test_reward_pair_index_is_skipped_when_duplicates_exist(database_factory, alembic_config, capsys):
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, ACCOUNT_LOGO_IMAGE_HEAD)
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO account (id, name, currency, opening_balance) VALUES (101, '測試卡', 'TWD', 0)"))
            conn.execute(text(
                "INSERT INTO reward_rule (id, account_id, name, method, rate, posting) "
                "VALUES (301, 101, '測試規則', 'percent', 1, 'after_window')"))
            for i in (1, 2, 3):
                conn.execute(text(
                    "INSERT INTO ledger_entry (id, account_id, kind, amount, currency, entry_date, source, "
                    "reward_rule_id, reward_source_entry_id) VALUES "
                    f"({i}, 101, 'expense', 1, 'TWD', '2026-10-01', 'manual', "
                    f"{'NULL' if i == 1 else 301}, {'NULL' if i == 1 else 1})"))
    finally:
        engine.dispose()
    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert not _index_present(url, "ux_ledger_entry_reward_source_rule")
    assert "ux_ledger_entry_reward_source_rule skipped: 1 duplicate pairs" in capsys.readouterr().out


def test_einvoice_round_trip(database_factory, alembic_config):
    url = database_factory()
    cfg = alembic_config(url)
    tables = {"einvoice", "einvoice_item", "einvoice_link", "einvoice_seller_mute"}
    command.upgrade(cfg, EINVOICE_HEAD)
    assert _version(url) == EINVOICE_HEAD
    engine = create_engine(url)
    try:
        assert tables <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()

    command.downgrade(cfg, REWARD_ACCRUAL_HEAD)
    assert _version(url) == REWARD_ACCRUAL_HEAD
    engine = create_engine(url)
    try:
        assert not tables & set(inspect(engine).get_table_names())
        with engine.connect() as conn:
            types = conn.execute(text("SELECT typname FROM pg_type WHERE typname LIKE 'einvoice_%'")).scalars().all()
        assert types == []
    finally:
        engine.dispose()

    command.upgrade(cfg, EINVOICE_HEAD)
    assert _version(url) == EINVOICE_HEAD


def test_cash_equivalent_round_trip(database_factory, alembic_config):
    """PR A2: `account.cash_equivalent` arrives NOT NULL DEFAULT false and leaves cleanly."""
    url = database_factory()
    cfg = alembic_config(url)

    def columns():
        engine = create_engine(url)
        try:
            return {c["name"]: c for c in inspect(engine).get_columns("account")}
        finally:
            engine.dispose()

    command.upgrade(cfg, CASH_EQUIVALENT_HEAD)
    assert _version(url) == CASH_EQUIVALENT_HEAD
    column = columns()["cash_equivalent"]
    assert (column["nullable"], str(column["default"])) == (False, "false")

    command.downgrade(cfg, EINVOICE_HEAD)
    assert _version(url) == EINVOICE_HEAD
    assert "cash_equivalent" not in columns()

    command.upgrade(cfg, CASH_EQUIVALENT_HEAD)
    assert _version(url) == CASH_EQUIVALENT_HEAD


def test_debt_state_event_round_trip(database_factory, alembic_config):
    """#401: `debt_state_event` arrives without a foreign key to the entry (it outlives the entry) and leaves cleanly."""
    url = database_factory()
    cfg = alembic_config(url)

    def look(read):
        engine = create_engine(url)
        try:
            return read(inspect(engine))
        finally:
            engine.dispose()

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert look(lambda i: i.get_foreign_keys("debt_state_event")) == []
    assert look(lambda i: [c["name"] for c in i.get_check_constraints("debt_state_event")]) == [
        "ck_debt_state_event_action"]
    assert look(lambda i: [(x["name"], x["column_names"]) for x in i.get_indexes("debt_state_event")]) == [
        ("ix_debt_state_event_entry_id", ["entry_id", "id"])]

    command.downgrade(cfg, CASH_EQUIVALENT_HEAD)
    assert _version(url) == CASH_EQUIVALENT_HEAD
    assert "debt_state_event" not in look(lambda i: i.get_table_names())

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD


def test_per_unit_reward_multiplier_round_trip(database_factory, alembic_config):
    """#310: `reward_rule.unit_reward` (nullable) and `spend_rounding` (existing enum, default keep) arrive and leave
    cleanly; a rule stored before the upgrade reads back with the defaults."""
    url = database_factory()
    cfg = alembic_config(url)

    def columns() -> dict:
        engine = create_engine(url)
        try:
            return {c["name"]: c for c in inspect(engine).get_columns("reward_rule")}
        finally:
            engine.dispose()

    command.upgrade(cfg, DEBT_EVENT_HEAD)
    assert not {"unit_reward", "spend_rounding"} & set(columns())
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            account_id = conn.execute(text(
                "INSERT INTO account (name, currency) VALUES ('測試卡', 'TWD') RETURNING id"
            )).scalar_one()
            conn.execute(text(
                "INSERT INTO reward_rule (account_id, name, method, unit_spend, posting) "
                "VALUES (:a, '每滿額', 'per_unit', 30, 'after_window')"), {"a": account_id})
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    cols = columns()
    assert cols["unit_reward"]["nullable"] is True and cols["spend_rounding"]["nullable"] is False
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT unit_reward, spend_rounding::text FROM reward_rule")).one() == (None, "keep")
    finally:
        engine.dispose()

    command.downgrade(cfg, DEBT_EVENT_HEAD)
    assert _version(url) == DEBT_EVENT_HEAD
    assert not {"unit_reward", "spend_rounding"} & set(columns())

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD


def test_budget_identity_unique_round_trip(database_factory, alembic_config):
    """#252: `uq_budget_identity_live` arrives on upgrade and leaves on downgrade; `ix_budget_identity` stays."""
    url = database_factory()
    cfg = alembic_config(url)

    command.upgrade(cfg, UNIT_REWARD_HEAD)
    assert _index_present(url, "ix_budget_identity")
    assert not _index_present(url, "uq_budget_identity_live")

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert _index_present(url, "ix_budget_identity")
    assert _index_present(url, "uq_budget_identity_live")
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            indexdef = conn.execute(
                text("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_budget_identity_live'")
            ).scalar_one()
    finally:
        engine.dispose()
    assert indexdef.startswith("CREATE UNIQUE INDEX")
    assert "coalesce" in indexdef.lower()
    assert "NOT archived" in indexdef

    command.downgrade(cfg, UNIT_REWARD_HEAD)
    assert _version(url) == UNIT_REWARD_HEAD
    assert _index_present(url, "ix_budget_identity")
    assert not _index_present(url, "uq_budget_identity_live")

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert _index_present(url, "uq_budget_identity_live")


def test_reward_rule_excluded_categories_round_trip(database_factory, alembic_config):
    """#507: `reward_rule.excluded_category_ids` (INTEGER[], NOT NULL, default '{}') arrives and leaves cleanly;
    an existing rule reads back with an empty list."""
    url = database_factory()
    cfg = alembic_config(url)

    def columns() -> dict:
        engine = create_engine(url)
        try:
            return {c["name"]: c for c in inspect(engine).get_columns("reward_rule")}
        finally:
            engine.dispose()

    command.upgrade(cfg, BUDGET_IDENTITY_HEAD)
    assert "excluded_category_ids" not in columns()
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            account_id = conn.execute(text(
                "INSERT INTO account (name, currency) VALUES ('Test Card', 'TWD') RETURNING id"
            )).scalar_one()
            conn.execute(text(
                "INSERT INTO reward_rule (account_id, name, method, rate, posting, is_basic) "
                "VALUES (:a, 'Basic 1%', 'percent', 1, 'after_window', true)"), {"a": account_id})
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    col = columns()["excluded_category_ids"]
    assert col["nullable"] is False
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT excluded_category_ids FROM reward_rule")).scalar_one() == []
    finally:
        engine.dispose()

    command.downgrade(cfg, BUDGET_IDENTITY_HEAD)
    assert _version(url) == BUDGET_IDENTITY_HEAD
    assert "excluded_category_ids" not in columns()

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert "excluded_category_ids" in columns()


def test_account_balance_alert_round_trip(database_factory, alembic_config):
    """add-balance-alerts: `account.balance_alert_below` (NUMERIC(20,4), nullable, no default) arrives with its
    `>= 0` check, leaves an existing account without a threshold, and goes away cleanly."""
    url = database_factory()
    cfg = alembic_config(url)

    def account_shape() -> tuple[dict, set[str]]:
        engine = create_engine(url)
        try:
            inspector = inspect(engine)
            columns = {c["name"]: c for c in inspector.get_columns("account")}
            return columns, {check["name"] for check in inspector.get_check_constraints("account")}
        finally:
            engine.dispose()

    command.upgrade(cfg, CARD_FEED_HEAD)
    columns, checks = account_shape()
    assert "balance_alert_below" not in columns and "ck_account_balance_alert_nonneg" not in checks
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO account (name, currency) VALUES ('測試活存', 'TWD')"))
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    columns, checks = account_shape()
    column = columns["balance_alert_below"]
    assert (str(column["type"]), column["nullable"], column["default"]) == ("NUMERIC(20, 4)", True, None)
    assert "ck_account_balance_alert_nonneg" in checks
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT balance_alert_below FROM account")).scalar_one() is None
        with engine.begin() as conn:
            conn.execute(text("UPDATE account SET balance_alert_below = 0"))  # zero is allowed
        with pytest.raises(IntegrityError, match="ck_account_balance_alert_nonneg"):
            with engine.begin() as conn:
                conn.execute(text("UPDATE account SET balance_alert_below = -0.0001"))
        with engine.begin() as conn:
            conn.execute(text("UPDATE account SET balance_alert_below = 5000"))
    finally:
        engine.dispose()

    # The downgrade drops the column with whatever threshold it holds: the value is a display preference.
    command.downgrade(cfg, CARD_FEED_HEAD)
    assert _version(url) == CARD_FEED_HEAD
    columns, checks = account_shape()
    assert "balance_alert_below" not in columns and "ck_account_balance_alert_nonneg" not in checks

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert "balance_alert_below" in account_shape()[0]


def test_pinned_flags_round_trip(database_factory, alembic_config):
    """add-pinned-accounts-categories: `account.is_pinned` and `category.is_pinned` arrive NOT NULL DEFAULT false,
    leave every existing row unpinned, and go away cleanly. The revision is the only head."""
    from alembic.script import ScriptDirectory

    url = database_factory()
    cfg = alembic_config(url)
    assert ScriptDirectory.from_config(cfg).get_heads() == [CARD_FEED_HANDOVER_HEAD]

    def columns(table: str) -> dict:
        engine = create_engine(url)
        try:
            return {c["name"]: c for c in inspect(engine).get_columns(table)}
        finally:
            engine.dispose()

    command.upgrade(cfg, BALANCE_ALERT_HEAD)
    assert "is_pinned" not in columns("account") and "is_pinned" not in columns("category")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO account (name, currency) VALUES ('0000 測試活存', 'TWD')"))
            conn.execute(text("INSERT INTO category (kind, name) VALUES ('expense', '0000 測試分類')"))
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    for table in ("account", "category"):
        column = columns(table)["is_pinned"]
        assert (str(column["type"]), column["nullable"], str(column["default"])) == ("BOOLEAN", False, "false")
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT is_pinned FROM account")).scalar_one() is False
            assert conn.execute(text("SELECT is_pinned FROM category")).scalar_one() is False
        with engine.begin() as conn:
            conn.execute(text("UPDATE account SET is_pinned = true"))
            conn.execute(text("UPDATE category SET is_pinned = true"))
    finally:
        engine.dispose()

    # The downgrade drops both columns with whatever they hold: a pin is a display preference.
    command.downgrade(cfg, BALANCE_ALERT_HEAD)
    assert _version(url) == BALANCE_ALERT_HEAD
    assert "is_pinned" not in columns("account") and "is_pinned" not in columns("category")

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert "is_pinned" in columns("account") and "is_pinned" in columns("category")


def test_card_feed_matching_columns_round_trip(database_factory, alembic_config):
    """card feed step 2: nullable matching/review columns and indexes arrive and leave cleanly."""
    from alembic.script import ScriptDirectory

    url = database_factory()
    cfg = alembic_config(url)
    assert ScriptDirectory.from_config(cfg).get_heads() == [CARD_FEED_HANDOVER_HEAD]

    def feed_shape() -> tuple[dict, set[str], set[str]]:
        engine = create_engine(url)
        try:
            inspector = inspect(engine)
            cols = {c["name"]: c for c in inspector.get_columns("feed_transaction")}
            checks = {c["name"] for c in inspector.get_check_constraints("feed_transaction")}
            indexes = {i["name"] for i in inspector.get_indexes("feed_transaction")}
            return cols, checks, indexes
        finally:
            engine.dispose()

    new_cols = {"kind", "review_reason", "hint_entry_id", "matched_at"}
    command.upgrade(cfg, PINS_HEAD)
    cols, checks, indexes = feed_shape()
    assert not (new_cols & set(cols))

    command.upgrade(cfg, CARD_FEED_MATCH_HEAD)
    assert _version(url) == CARD_FEED_MATCH_HEAD
    cols, checks, indexes = feed_shape()
    assert new_cols <= set(cols)
    assert all(cols[name]["nullable"] is True for name in new_cols)
    assert {"ck_feed_transaction_kind", "ck_feed_transaction_review_reason"} <= checks
    assert {"ix_feed_transaction_state_posted", "ux_feed_transaction_connection_ledger_entry"} <= indexes

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    cols, checks, indexes = feed_shape()
    assert {"ix_feed_transaction_state_posted", "ux_feed_transaction_ledger_entry"} <= indexes

    command.downgrade(cfg, PINS_HEAD)
    assert _version(url) == PINS_HEAD
    cols, checks, indexes = feed_shape()
    assert not (new_cols & set(cols))
    assert not ({"ck_feed_transaction_kind", "ck_feed_transaction_review_reason"} & checks)
    assert not (
        {
            "ix_feed_transaction_state_posted",
            "ux_feed_transaction_connection_ledger_entry",
            "ux_feed_transaction_ledger_entry",
        }
        & indexes
    )

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert new_cols <= set(feed_shape()[0])


def test_card_feed_action_columns_round_trip(database_factory, alembic_config):
    """card feed step 3: nullable decision columns and unpaired_payment reason arrive and leave cleanly,
    step 2 writes keep working on the upgraded schema, and downgrade enforces the unpaired_payment precondition."""
    from alembic.script import ScriptDirectory

    url = database_factory()
    cfg = alembic_config(url)
    assert ScriptDirectory.from_config(cfg).get_heads() == [CARD_FEED_HANDOVER_HEAD]

    def feed_columns() -> dict:
        engine = create_engine(url)
        try:
            return {c["name"]: c for c in inspect(engine).get_columns("feed_transaction")}
        finally:
            engine.dispose()

    new_cols = {"decided_at", "decided_by", "decision_note"}
    command.upgrade(cfg, CARD_FEED_MATCH_HEAD)
    assert not (new_cols & set(feed_columns()))

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    cols = feed_columns()
    assert new_cols <= set(cols)
    assert all(cols[name]["nullable"] is True for name in new_cols)

    # Step 2 code (writing only pre-step-3 columns) continues to work untouched on the upgraded schema.
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn_id = conn.execute(
                text(
                    "INSERT INTO feed_connection (label, environment) "
                    "VALUES ('0000 Test Card', 'sandbox') RETURNING id"
                )
            ).scalar_one()
            run_id = conn.execute(
                text("INSERT INTO feed_sync_run (connection_id) VALUES (:c) RETURNING id"),
                {"c": conn_id},
            ).scalar_one()
            tx_id = conn.execute(
                text(
                    "INSERT INTO feed_transaction ("
                    "connection_id, provider_transaction_id, provider_account_id, pending, provider_pending, "
                    "provider_date, posted_date, amount, currency, first_seen_run_id, last_seen_run_id, "
                    "state, kind, review_reason"
                    ") VALUES ("
                    ":c, '0000-tx-mig-01', '0000-acct-mig-01', false, false, "
                    "'2026-03-05', '2026-03-05', 250.00, 'USD', :r, :r, "
                    "'review', 'payment', 'unpaired_payment'"
                    ") RETURNING id"
                ),
                {"c": conn_id, "r": run_id},
            ).scalar_one()
            decided = conn.execute(
                text("SELECT decided_at, decided_by, decision_note FROM feed_transaction WHERE id = :id"),
                {"id": tx_id},
            ).one()
            assert decided == (None, None, None)
    finally:
        engine.dispose()

    # Downgrade precondition: fails while an unpaired_payment row exists.
    with pytest.raises(IntegrityError, match="ck_feed_transaction_review_reason"):
        command.downgrade(cfg, CARD_FEED_MATCH_HEAD)
    assert _version(url) == CARD_FEED_HANDOVER_HEAD

    # Clear the precondition row, then downgrade succeeds and restores the narrower check constraint.
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE feed_transaction SET state = 'staged', review_reason = NULL "
                    "WHERE review_reason = 'unpaired_payment'"
                )
            )
    finally:
        engine.dispose()

    command.downgrade(cfg, CARD_FEED_MATCH_HEAD)
    assert _version(url) == CARD_FEED_MATCH_HEAD
    assert not (new_cols & set(feed_columns()))

    engine = create_engine(url)
    try:
        with pytest.raises(IntegrityError, match="ck_feed_transaction_review_reason"):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE feed_transaction SET state = 'review', review_reason = 'unpaired_payment' "
                        "WHERE provider_transaction_id = '0000-tx-mig-01'"
                    )
                )
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert new_cols <= set(feed_columns())


def test_card_feed_handover_upgrade_refuses_duplicate_claims_until_resolved(database_factory, alembic_config):
    """#650: upgrading to d4f9b2e6a1c8 checks for duplicate active claims across connections before creating
    ux_feed_transaction_ledger_entry, fails with details listing entry and row ids, and succeeds once resolved."""
    url = database_factory()
    cfg = alembic_config(url)
    command.upgrade(cfg, CARD_FEED_ACTIONS_HEAD)

    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            c1 = conn.execute(
                text("INSERT INTO feed_connection (label, environment) VALUES ('0000 Dup 1', 'sandbox') RETURNING id")
            ).scalar_one()
            c2 = conn.execute(
                text("INSERT INTO feed_connection (label, environment) VALUES ('0000 Dup 2', 'sandbox') RETURNING id")
            ).scalar_one()
            r1 = conn.execute(
                text("INSERT INTO feed_sync_run (connection_id) VALUES (:c) RETURNING id"), {"c": c1}
            ).scalar_one()
            r2 = conn.execute(
                text("INSERT INTO feed_sync_run (connection_id) VALUES (:c) RETURNING id"), {"c": c2}
            ).scalar_one()
            # Active cross-connection duplicate on ledger_entry_id=501 (matched + created).
            tx1 = conn.execute(
                text(
                    "INSERT INTO feed_transaction ("
                    "connection_id, provider_transaction_id, provider_account_id, pending, provider_pending, "
                    "provider_date, posted_date, amount, currency, first_seen_run_id, last_seen_run_id, "
                    "state, ledger_entry_id"
                    ") VALUES ("
                    ":c, '0000-dup-claim-1', '0000-acct-1', false, false, "
                    "'2031-03-14', '2031-03-14', -120.00, 'USD', :r, :r, 'matched', 501"
                    ") RETURNING id"
                ),
                {"c": c1, "r": r1},
            ).scalar_one()
            tx2 = conn.execute(
                text(
                    "INSERT INTO feed_transaction ("
                    "connection_id, provider_transaction_id, provider_account_id, pending, provider_pending, "
                    "provider_date, posted_date, amount, currency, first_seen_run_id, last_seen_run_id, "
                    "state, ledger_entry_id"
                    ") VALUES ("
                    ":c, '0000-dup-claim-2', '0000-acct-2', false, false, "
                    "'2031-03-15', '2031-03-15', -120.00, 'USD', :r, :r, 'created', 501"
                    ") RETURNING id"
                ),
                {"c": c2, "r": r2},
            ).scalar_one()
            # Non-conflicting pair on ledger_entry_id=502 (only one active row; the other is in review).
            conn.execute(
                text(
                    "INSERT INTO feed_transaction ("
                    "connection_id, provider_transaction_id, provider_account_id, pending, provider_pending, "
                    "provider_date, posted_date, amount, currency, first_seen_run_id, last_seen_run_id, "
                    "state, ledger_entry_id"
                    ") VALUES ("
                    ":c, '0000-ok-claim-1', '0000-acct-1', false, false, "
                    "'2031-03-16', '2031-03-16', -88.50, 'USD', :r, :r, 'matched', 502"
                    ")"
                ),
                {"c": c1, "r": r1},
            )
            conn.execute(
                text(
                    "INSERT INTO feed_transaction ("
                    "connection_id, provider_transaction_id, provider_account_id, pending, provider_pending, "
                    "provider_date, posted_date, amount, currency, first_seen_run_id, last_seen_run_id, "
                    "state, ledger_entry_id"
                    ") VALUES ("
                    ":c, '0000-ok-review-2', '0000-acct-2', false, false, "
                    "'2031-03-16', '2031-03-16', -88.50, 'USD', :r, :r, 'review', 502"
                    ")"
                ),
                {"c": c2, "r": r2},
            )
    finally:
        engine.dispose()

    with pytest.raises(RuntimeError) as excinfo:
        command.upgrade(cfg, "head")

    message = str(excinfo.value)
    assert "ux_feed_transaction_ledger_entry" in message
    assert "1 duplicate active claim(s)" in message
    assert "ledger_entry_id=501" in message
    assert f"id={tx1}" in message and f"id={tx2}" in message
    assert "ledger_entry_id=502" not in message
    assert "Unlink or ignore" in message
    assert _version(url) == CARD_FEED_ACTIONS_HEAD
    assert _index_present(url, "ux_feed_transaction_connection_ledger_entry")
    assert not _index_present(url, "ux_feed_transaction_ledger_entry")

    # Resolve the conflict by ignoring one of the duplicate rows, then rerun the upgrade.
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE feed_transaction SET state = 'ignored', ledger_entry_id = NULL WHERE id = :id"),
                {"id": tx2},
            )
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    assert _version(url) == CARD_FEED_HANDOVER_HEAD
    assert _index_present(url, "ux_feed_transaction_ledger_entry")
    assert not _index_present(url, "ux_feed_transaction_connection_ledger_entry")
