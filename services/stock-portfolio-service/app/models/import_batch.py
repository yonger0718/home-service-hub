"""One posted broker file with its preview, the ledger rows its confirmation wrote, and what the folder job reports."""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import deferred
from sqlalchemy.sql import func

from ..database import Base

IMPORT_BATCH_STATES = ("waiting", "confirmed", "rejected", "undone")
_STATES_SQL = ", ".join(f"'{state}'" for state in IMPORT_BATCH_STATES)
_OPEN_SQL = "state IN ('waiting', 'confirmed')"


class BrokerImportBatch(Base):
    """A file and the preview made of it. The file's bytes go after the retention period; the row stays."""

    __tablename__ = "broker_import_batch"
    __table_args__ = (
        CheckConstraint(f"state IN ({_STATES_SQL})", name="ck_broker_import_batch_state"),
        CheckConstraint("state <> 'waiting' OR file_bytes IS NOT NULL", name="ck_broker_import_batch_waiting_file"),
        # One file is waiting or confirmed once; a rejected or undone one may be posted again.
        Index(
            "uq_broker_import_batch_open_file", "broker", "file_sha256", unique=True,
            postgresql_where=text(_OPEN_SQL), sqlite_where=text(_OPEN_SQL),
        ),
        Index("ix_broker_import_batch_state", "state"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    broker = Column(String(32), nullable=False)
    state = Column(String(16), nullable=False)
    file_name = Column(String(255), nullable=True)       # as posted; for display, never used to recognise a file
    file_sha256 = Column(String(64), nullable=False)
    file_size = Column(Integer, nullable=False)
    file_bytes = deferred(Column(LargeBinary, nullable=True))
    held_from = Column(Date, nullable=False)             # rows of this day and later are held; never changes
    coverage_start = Column(Date, nullable=True)
    coverage_end = Column(Date, nullable=True)
    rows_new = Column(Integer, nullable=False)
    rows_duplicate = Column(Integer, nullable=False)
    rows_held = Column(Integer, nullable=False)
    rows_flagged = Column(Integer, nullable=False)
    rows_error = Column(Integer, nullable=False)
    preview_rows = deferred(Column(JSON, nullable=False))
    preview_digest = Column(String(64), nullable=False)
    warnings = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    previewed_at = Column(DateTime(timezone=True), nullable=False)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    rejected_at = Column(DateTime(timezone=True), nullable=True)
    undone_at = Column(DateTime(timezone=True), nullable=True)


class BrokerImportBatchItem(Base):
    """A ledger row a confirmation wrote. The ledger row is named by id only, with no foreign key: the record must
    not keep a ledger row from being removed."""

    __tablename__ = "broker_import_batch_item"
    __table_args__ = (
        CheckConstraint(
            "(ledger_transaction_id IS NULL) <> (ledger_cash_flow_id IS NULL)",
            name="ck_broker_import_batch_item_one_target",
        ),
        UniqueConstraint("batch_id", "row_number", name="uq_broker_import_batch_item_row"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    batch_id = Column(Integer, ForeignKey("broker_import_batch.id"), nullable=False)
    row_number = Column(Integer, nullable=False)          # the file's data row, counted from 1
    ledger_transaction_id = Column(Integer, nullable=True)
    ledger_cash_flow_id = Column(Integer, nullable=True)
    row_digest = Column(String(64), nullable=False)       # what the row was when it was written


FOLDER_RUN_RESULTS = ("ok", "failed")
_RESULTS_SQL = ", ".join(f"'{result}'" for result in FOLDER_RUN_RESULTS)


class BrokerImportFolderRun(Base):
    """One run of the job that posts the files of the import folder: its result and counts, nothing about a file."""

    __tablename__ = "broker_import_folder_run"
    __table_args__ = (CheckConstraint(f"result IN ({_RESULTS_SQL})", name="ck_broker_import_folder_run_result"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    broker = Column(String(32), nullable=False)
    finished_at = Column(DateTime(timezone=True), nullable=False)
    result = Column(String(16), nullable=False)
    error_kind = Column(String(40), nullable=True)
    files_seen = Column(Integer, nullable=False)
    files_posted = Column(Integer, nullable=False)
    files_known = Column(Integer, nullable=False)
    files_skipped = Column(Integer, nullable=False)
    files_failed = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class BrokerImportMailDay(Base):
    """A New York calendar day on which the broker sent a trade confirmation mail. The day is all that is known."""

    __tablename__ = "broker_import_mail_day"
    __table_args__ = (UniqueConstraint("broker", "day", name="uq_broker_import_mail_day"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    broker = Column(String(32), nullable=False)
    day = Column(Date, nullable=False)
    first_seen_at = Column(DateTime(timezone=True), nullable=False)
