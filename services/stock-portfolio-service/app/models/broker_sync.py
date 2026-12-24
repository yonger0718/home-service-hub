"""Broker sync connection and staging tables."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DDL,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import attributes, validates
from sqlalchemy.sql import expression, func

from ..database import Base, TimestampMixin

CONNECTION_PURPOSES = ("brokerage", "credit_card")
CONNECTION_ENVIRONMENTS = ("sandbox", "production")
CONNECTION_STATUSES = (
    "pending",
    "choice_pending",  # one link session returned several Items; the owner has not picked one yet
    "unverified",
    "active",
    "login_required",
    "disabled",
)
HISTORY_STATUSES = ("partial", "complete")
SYNC_RUN_KINDS = ("transactions", "holdings")
SYNC_RUN_RESULTS = ("ok", "not_ready", "error")
STAGED_TX_STATES = ("staged", "matched_existing", "posted", "ignored", "review", "error")


class EnvironmentImmutable(ValueError):
    """Raised when an attempt is made to change a connection's environment."""


def _in_sql(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class BrokerConnection(Base, TimestampMixin):
    __tablename__ = "broker_connection"
    __table_args__ = (
        CheckConstraint(
            _in_sql("status", CONNECTION_STATUSES),
            name="ck_broker_connection_status",
        ),
        CheckConstraint(
            _in_sql("history_status", HISTORY_STATUSES),
            name="ck_broker_connection_history_status",
        ),
        CheckConstraint(
            _in_sql("purpose", CONNECTION_PURPOSES),
            name="ck_broker_connection_purpose",
        ),
        CheckConstraint(
            _in_sql("environment", CONNECTION_ENVIRONMENTS),
            name="ck_broker_connection_environment",
        ),
        CheckConstraint(
            "automatic = false OR environment = 'production'",
            name="ck_broker_connection_automatic_env",
        ),
        Index(
            "uq_broker_connection_automatic",
            "broker",
            unique=True,
            postgresql_where=sa.text("automatic IS TRUE"),
            sqlite_where=sa.text("automatic = 1"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    purpose = Column(String(16), nullable=False)
    broker = Column(String(32), nullable=False)
    source = Column(String(16), nullable=False, default="plaid", server_default="plaid")
    environment = Column(String(16), nullable=False)
    access_token_enc = Column(Text, nullable=True)
    item_id_enc = Column(Text, nullable=True)
    link_token_enc = Column(Text, nullable=True)
    link_expires_at = Column(DateTime(timezone=True), nullable=True)
    # Set on every row that came out of one link session with several Items (the first row's id).
    link_group = Column(Integer, nullable=True)
    institution_id = Column(String(32), nullable=True)
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    automatic = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default=expression.false(),
    )
    history_status = Column(
        String(16),
        nullable=False,
        default="partial",
        server_default="partial",
    )
    history_ready_at = Column(DateTime(timezone=True), nullable=True)
    earliest_trade_date = Column(Date, nullable=True)
    total_transactions = Column(Integer, nullable=True)
    history_confirmed_at = Column(DateTime(timezone=True), nullable=True)
    last_sync_at = Column(DateTime(timezone=True), nullable=True)
    last_error_code = Column(String(64), nullable=True)
    # When the person's consent at the institution ends, as /item/get reports it. NULL with
    # consent_checked_at set means "the source gave no date"; it never means "does not expire".
    consent_expires_at = Column(DateTime(timezone=True), nullable=True)
    consent_checked_at = Column(DateTime(timezone=True), nullable=True)
    # The smallest reminder threshold (days before expiry) already sent for the current date.
    consent_reminder_days = Column(Integer, nullable=True)
    # The consent end date that reminder was sent for; another date starts the reminders over.
    consent_reminder_for = Column(DateTime(timezone=True), nullable=True)
    # Set when the one "needs a login" warning was logged; cleared by the next complete sync.
    login_alerted_at = Column(DateTime(timezone=True), nullable=True)
    # Public tokens of the link session that could not be exchanged yet (several Items only).
    link_unresolved = Column(Integer, nullable=True)
    # When the accounts were first listed, and when account selection was last opened in update
    # mode. Only a first listing with no account selection before it enables accounts by default.
    accounts_listed_at = Column(DateTime(timezone=True), nullable=True)
    account_selection_at = Column(DateTime(timezone=True), nullable=True)

    @validates("environment")
    def _validate_environment(self, _key: str, value: str) -> str:
        state = sa.inspect(self)
        if state.persistent:
            current = state.dict.get("environment")
            if current is None:
                loaded = state.attrs.environment.loaded_value
                current = self.environment if loaded is attributes.NO_VALUE else loaded
            if current is not None and value != current:
                raise EnvironmentImmutable("broker_connection.environment is immutable")
        return value

    def __repr__(self) -> str:
        return (
            f"BrokerConnection(id={self.id!r}, broker={self.broker!r}, "
            f"status={self.status!r})"
        )


_SQLITE_ENV_IMMUTABLE_TRIGGER = DDL(
    """
    CREATE TRIGGER trg_broker_connection_environment_immutable
    BEFORE UPDATE OF environment ON broker_connection
    FOR EACH ROW
    WHEN OLD.environment <> NEW.environment
    BEGIN
        SELECT RAISE(ABORT, 'broker_connection.environment is immutable');
    END
    """
)

_PG_ENV_IMMUTABLE_FUNCTION = DDL(
    """
    CREATE OR REPLACE FUNCTION fn_broker_connection_environment_immutable()
    RETURNS trigger AS $$
    BEGIN
        IF NEW.environment IS DISTINCT FROM OLD.environment THEN
            RAISE EXCEPTION 'broker_connection.environment is immutable';
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
    """
)

_PG_ENV_IMMUTABLE_TRIGGER = DDL(
    """
    CREATE TRIGGER trg_broker_connection_environment_immutable
    BEFORE UPDATE OF environment ON broker_connection
    FOR EACH ROW
    EXECUTE FUNCTION fn_broker_connection_environment_immutable()
    """
)

event.listen(
    BrokerConnection.__table__,
    "after_create",
    _SQLITE_ENV_IMMUTABLE_TRIGGER.execute_if(dialect="sqlite"),
)
event.listen(
    BrokerConnection.__table__,
    "after_create",
    _PG_ENV_IMMUTABLE_FUNCTION.execute_if(dialect="postgresql"),
)
event.listen(
    BrokerConnection.__table__,
    "after_create",
    _PG_ENV_IMMUTABLE_TRIGGER.execute_if(dialect="postgresql"),
)


class BrokerConnectionAccount(Base, TimestampMixin):
    __tablename__ = "broker_connection_account"
    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "source_account_id",
            name="uq_broker_connection_account_source_id",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    connection_id = Column(
        Integer,
        ForeignKey("broker_connection.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_account_id = Column(String(128), nullable=False)
    mask = Column(String(16), nullable=True)
    name = Column(String(255), nullable=False, default="", server_default="")
    type = Column(String(64), nullable=False, default="", server_default="")
    subtype = Column(String(64), nullable=True)
    enabled = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default=expression.false(),
    )
    # Set when the source stops listing the account (the person no longer shares it). The row and
    # everything staged for it stay; the account is disabled and cannot be enabled while this is set.
    unshared_at = Column(DateTime(timezone=True), nullable=True)


class BrokerSyncRun(Base):
    __tablename__ = "broker_sync_run"
    __table_args__ = (
        CheckConstraint(
            _in_sql("kind", SYNC_RUN_KINDS),
            name="ck_broker_sync_run_kind",
        ),
        CheckConstraint(
            f"result IS NULL OR {_in_sql('result', SYNC_RUN_RESULTS)}",
            name="ck_broker_sync_run_result",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    connection_id = Column(Integer, ForeignKey("broker_connection.id"), nullable=False)
    kind = Column(String(16), nullable=False)
    window_start = Column(Date, nullable=True)
    window_end = Column(Date, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)
    result = Column(String(16), nullable=True)
    error_code = Column(String(64), nullable=True)
    rows_seen = Column(Integer, nullable=False, default=0, server_default="0")
    rows_new = Column(Integer, nullable=False, default=0, server_default="0")
    rows_changed = Column(Integer, nullable=False, default=0, server_default="0")
    rows_error = Column(Integer, nullable=False, default=0, server_default="0")
    # JSON list of the source account ids this run asked for. A run says nothing about an account
    # that is not in this list.
    requested_accounts = Column(Text, nullable=True)
    # Set when the last successful sync is further back than the source can deliver: the days
    # from gap_start to gap_end could not be fetched.
    gap_start = Column(Date, nullable=True)
    gap_end = Column(Date, nullable=True)
    earliest_date_seen = Column(Date, nullable=True)
    complete_fetch = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default=expression.false(),
    )


class BrokerSyncRaw(Base):
    __tablename__ = "broker_sync_raw"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_broker_sync_raw_run_seq"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(
        Integer,
        ForeignKey("broker_sync_run.id", ondelete="CASCADE"),
        nullable=False,
    )
    seq = Column(Integer, nullable=False)
    endpoint = Column(String(64), nullable=False)
    body = Column(Text, nullable=False)
    sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class BrokerSourceTransaction(Base, TimestampMixin):
    __tablename__ = "broker_source_transaction"
    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "source_transaction_id",
            name="uq_broker_source_tx_conn_src_id",
        ),
        CheckConstraint(
            _in_sql("state", STAGED_TX_STATES),
            name="ck_broker_source_transaction_state",
        ),
        # Only a row in state error may lack an amount, a currency or a date.
        CheckConstraint(
            "state = 'error' OR (amount IS NOT NULL AND currency IS NOT NULL AND posting_date IS NOT NULL)",
            name="ck_broker_source_transaction_complete",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    connection_id = Column(Integer, ForeignKey("broker_connection.id"), nullable=False)
    source_transaction_id = Column(String(128), nullable=False)
    source_account_id = Column(String(128), nullable=False)
    source_type = Column(String(64), nullable=False)
    source_subtype = Column(String(64), nullable=True)
    kind = Column(String(16), nullable=False)
    symbol = Column(String(32), nullable=True)
    security_name = Column(Text, nullable=True)
    # The source's type of the row's security. NULL: the row names no security, the source did not say, or the
    # row was stored before the column existed (the next sync fills it).
    security_type = Column(String(32), nullable=True)
    quantity = Column(Numeric(38, 18), nullable=True)
    price = Column(Numeric(38, 18), nullable=True)
    amount = Column(Numeric(38, 18), nullable=True)
    fees = Column(Numeric(38, 18), nullable=True)
    currency = Column(String(8), nullable=True)
    posting_date = Column(Date, nullable=True)
    transaction_datetime = Column(String(40), nullable=True)
    trade_date = Column(Date, nullable=True)
    trade_date_source = Column(String(24), nullable=True)
    first_seen_run_id = Column(Integer, ForeignKey("broker_sync_run.id"), nullable=False)
    last_seen_run_id = Column(Integer, ForeignKey("broker_sync_run.id"), nullable=False)
    state = Column(String(24), nullable=False, default="staged", server_default="staged")
    reason = Column(Text, nullable=True)
    # The source's own row, as received, kept when the row could not be stored as it is (state error).
    raw_json = Column(Text, nullable=True)
    ledger_transaction_id = Column(Integer, nullable=True)
    ledger_cash_flow_id = Column(Integer, nullable=True)
    # The batch that wrote the row to the ledger; cleared again when that batch is undone.
    posting_batch_id = Column(Integer, nullable=True)
    # What the ledger row was when the batch wrote it (a digest of its columns). An undo deletes the ledger row
    # only while it still is that; cleared with the batch id.
    posted_digest = Column(String(64), nullable=True)


class BrokerSourceHolding(Base):
    __tablename__ = "broker_source_holding"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(
        Integer,
        ForeignKey("broker_sync_run.id", ondelete="CASCADE"),
        nullable=False,
    )
    connection_id = Column(Integer, ForeignKey("broker_connection.id"), nullable=False)
    source_account_id = Column(String(128), nullable=False)
    symbol = Column(String(32), nullable=True)
    security_name = Column(Text, nullable=True)
    # The source's type of the security. NULL is "not known", never "not cash": nothing is concluded from it.
    security_type = Column(String(32), nullable=True)
    quantity = Column(Numeric(38, 18), nullable=True)
    cost_basis = Column(Numeric(38, 18), nullable=True)
    institution_price = Column(Numeric(38, 18), nullable=True)
    institution_value = Column(Numeric(38, 18), nullable=True)
    institution_price_as_of = Column(Date, nullable=True)
    currency = Column(String(8), nullable=True)
    # `error`: the row could not be stored as received; only raw_json holds it.
    state = Column(String(16), nullable=False, default="staged", server_default="staged")
    reason = Column(Text, nullable=True)
    raw_json = Column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("state IN ('staged', 'error')", name="ck_broker_source_holding_state"),
        CheckConstraint(
            "state = 'error' OR (quantity IS NOT NULL AND currency IS NOT NULL)",
            name="ck_broker_source_holding_complete",
        ),
    )


class BrokerResidueAcknowledgement(Base):
    """The owner's decision to leave one rounding residue open that no single adjustment row can close.

    Rows are only ever added: a changed ledger needs a new acknowledgement, not an updated one. Only the newest
    row of a connection and symbol counts.
    """

    __tablename__ = "broker_residue_acknowledgement"
    __table_args__ = (
        CheckConstraint(
            "length(trim(reason)) > 0",
            name="ck_broker_residue_acknowledgement_reason",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    connection_id = Column(Integer, ForeignKey("broker_connection.id"), nullable=False)
    symbol = Column(String(32), nullable=False)
    ledger_quantity = Column(Numeric(24, 8), nullable=False)  # for display only
    # The acknowledgement holds only while the symbol's rows and corporate actions still give this value.
    ledger_digest = Column(String(64), nullable=False)
    holdings_run_id = Column(Integer, ForeignKey("broker_sync_run.id"), nullable=False)
    reason = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class BrokerPostingBatch(Base):
    """One confirmed write of staged rows to the ledger: everything in it was written together, or nothing was.

    The rows of a batch are the staged rows that carry its id. A batch is undone as a whole and only while it is
    the connection's newest one; ``undone_at`` then records when.
    """

    __tablename__ = "broker_posting_batch"

    id = Column(Integer, primary_key=True, autoincrement=True)
    connection_id = Column(Integer, ForeignKey("broker_connection.id"), nullable=False)
    # The fetches the batch was planned from.
    transactions_run_id = Column(Integer, ForeignKey("broker_sync_run.id"), nullable=False)
    holdings_run_id = Column(Integer, ForeignKey("broker_sync_run.id"), nullable=False)
    confirmation = Column(String(64), nullable=False)   # the value the owner repeated
    rows_posted = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    undone_at = Column(DateTime(timezone=True), nullable=True)


class BrokerDeclaredHolding(Base):
    """The owner's own statement of what a broker without a connection holds of one symbol, and the adjustment
    row that was written on it.

    Rows are only ever added: nothing updates or deletes one. The adjustment row is named by id only, with no
    foreign key, like the ledger rows a staged row points at.
    """

    __tablename__ = "broker_declared_holding"
    __table_args__ = (
        CheckConstraint("length(trim(reason)) > 0", name="ck_broker_declared_holding_reason"),
        CheckConstraint("length(trim(confirmed_by)) > 0", name="ck_broker_declared_holding_confirmed_by"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    broker = Column(String(32), nullable=False)
    symbol = Column(String(32), nullable=False)
    market = Column(String(8), nullable=False)
    declared_quantity = Column(Numeric(24, 8), nullable=False)
    confirmed_on = Column(Date, nullable=False)          # the day the owner's statement is about
    reason = Column(Text, nullable=False)
    confirmed_by = Column(String(64), nullable=False)
    ledger_quantity = Column(Numeric(24, 8), nullable=False)  # before the adjustment; for display only
    ledger_digest = Column(String(64), nullable=False)   # of the rows and corporate actions it was planned on
    confirmation = Column(String(64), nullable=False)    # the value the owner repeated
    adjustment_transaction_id = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
