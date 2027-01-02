"""Card feed connection and staging tables (design: docs/superpowers/specs/2026-12-22-plaid-card-feed-design.md).

Nothing here touches ``ledger_entry``: provider rows live in ``feed_transaction`` and are only ever linked to the
ledger by later steps. Token columns hold ciphertext; staging rows hold real card data and stay in the database.
"""
import sqlalchemy as sa
from sqlalchemy import (
    Boolean, CheckConstraint, Column, DDL, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text,
    UniqueConstraint, event, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import attributes, validates

from app.database import Base, TimestampMixin

FEED_PURPOSES = ("credit_card",)
FEED_ENVIRONMENTS = ("sandbox", "production")
FEED_CONNECTION_STATUSES = (
    "pending",
    "choice_pending",  # one link session returned several Items; the owner has not picked one yet
    "unverified",
    "active",
    "login_required",
    "disabled",
)
FEED_HISTORY_STATUSES = ("partial", "complete")
FEED_RUN_RESULTS = ("ok", "not_ready", "error")
FEED_TRANSACTION_STATES = ("pending", "staged", "matched", "created", "review", "ignored", "out_of_scope")
FEED_TRANSACTION_KINDS = ("purchase", "refund", "payment", "reward")
FEED_REVIEW_REASONS = (
    "ambiguous",
    "near",
    "unrecorded",
    "unpaired_payment",
    "changed_after_link",
    "removed_after_link",
    "changed_after_decision",
    "ambiguous_successor",
    "unreadable",
)
# States in which a row is tied to a ledger entry; a provider change to such a row is the owner's to look at.
FEED_LINKED_STATES = ("matched", "created")


class FeedEnvironmentImmutable(ValueError):
    """Raised when an attempt is made to change a connection's environment."""


def _in_sql(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class FeedConnection(Base, TimestampMixin):
    __tablename__ = "feed_connection"
    __table_args__ = (
        CheckConstraint(_in_sql("purpose", FEED_PURPOSES), name="ck_feed_connection_purpose"),
        CheckConstraint(_in_sql("environment", FEED_ENVIRONMENTS), name="ck_feed_connection_environment"),
        CheckConstraint(_in_sql("status", FEED_CONNECTION_STATUSES), name="ck_feed_connection_status"),
        CheckConstraint(_in_sql("history_status", FEED_HISTORY_STATUSES), name="ck_feed_connection_history_status"),
        # Only a production connection can be an automatic source.
        CheckConstraint("automatic = false OR environment = 'production'", name="ck_feed_connection_automatic_env"),
    )

    id = Column(Integer, primary_key=True)
    purpose = Column(String(16), nullable=False, server_default=text("'credit_card'"))
    label = Column(String(32), nullable=False)  # the owner's name for the institution, e.g. the card issuer
    source = Column(String(16), nullable=False, server_default=text("'plaid'"))
    environment = Column(String(16), nullable=False)
    access_token_enc = Column(Text, nullable=True)
    item_id_enc = Column(Text, nullable=True)
    link_token_enc = Column(Text, nullable=True)
    link_expires_at = Column(DateTime(timezone=True), nullable=True)
    # Set on every row that came out of one link session with several Items (the first row's id).
    link_group = Column(Integer, nullable=True)
    link_unresolved = Column(Integer, nullable=True)
    institution_id = Column(String(32), nullable=True)
    status = Column(String(16), nullable=False, server_default=text("'pending'"))
    automatic = Column(Boolean, nullable=False, server_default=text("false"))
    # Where the next run starts. NULL: nothing was applied yet, the next run reads from the beginning.
    sync_cursor = Column(Text, nullable=True)
    # The provider's own word on how far its pull of the history is, as the last applied run reported it.
    update_status = Column(String(40), nullable=True)
    history_status = Column(String(16), nullable=False, server_default=text("'partial'"))
    history_ready_at = Column(DateTime(timezone=True), nullable=True)
    history_confirmed_at = Column(DateTime(timezone=True), nullable=True)
    last_sync_at = Column(DateTime(timezone=True), nullable=True)
    last_error_code = Column(String(64), nullable=True)
    # When the person's consent at the institution ends. NULL with consent_checked_at set means "the source gave
    # no date"; it never means "does not expire".
    consent_expires_at = Column(DateTime(timezone=True), nullable=True)
    consent_checked_at = Column(DateTime(timezone=True), nullable=True)
    consent_reminder_days = Column(Integer, nullable=True)
    consent_reminder_for = Column(DateTime(timezone=True), nullable=True)
    # Set when the one "needs a login" warning was logged; cleared by the next run that applies.
    login_alerted_at = Column(DateTime(timezone=True), nullable=True)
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
                raise FeedEnvironmentImmutable("feed_connection.environment is immutable")
        return value

    def __repr__(self) -> str:
        return f"FeedConnection(id={self.id!r}, label={self.label!r}, status={self.status!r})"


FEED_ENV_IMMUTABLE_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION fn_feed_connection_environment_immutable()
RETURNS trigger AS $$
BEGIN
    IF NEW.environment IS DISTINCT FROM OLD.environment THEN
        RAISE EXCEPTION 'feed_connection.environment is immutable';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""
FEED_ENV_IMMUTABLE_TRIGGER_SQL = """
CREATE TRIGGER trg_feed_connection_environment_immutable
BEFORE UPDATE OF environment ON feed_connection
FOR EACH ROW
EXECUTE FUNCTION fn_feed_connection_environment_immutable()
"""

event.listen(FeedConnection.__table__, "after_create", DDL(FEED_ENV_IMMUTABLE_FUNCTION_SQL))
event.listen(FeedConnection.__table__, "after_create", DDL(FEED_ENV_IMMUTABLE_TRIGGER_SQL))


class FeedConnectionAccount(Base, TimestampMixin):
    __tablename__ = "feed_connection_account"
    __table_args__ = (
        UniqueConstraint("connection_id", "source_account_id", name="uq_feed_connection_account_source_id"),
        # An account is synced only when the owner mapped it to a ledger card account.
        CheckConstraint("enabled = false OR ledger_account_id IS NOT NULL", name="ck_feed_connection_account_mapped"),
        CheckConstraint("enabled = false OR unshared_at IS NULL", name="ck_feed_connection_account_shared"),
        # One feed per ledger account: two enabled provider accounts on one card would both be matched against it.
        Index(
            "uq_feed_connection_account_ledger_enabled", "ledger_account_id", unique=True,
            postgresql_where=text("enabled IS TRUE"),
        ),
    )

    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("feed_connection.id", ondelete="CASCADE"), nullable=False)
    source_account_id = Column(String(128), nullable=False)
    mask = Column(String(16), nullable=True)
    name = Column(String(255), nullable=False, server_default=text("''"))
    type = Column(String(64), nullable=False, server_default=text("''"))
    subtype = Column(String(64), nullable=True)
    ledger_account_id = Column(Integer, ForeignKey("account.id"), nullable=True)
    enabled = Column(Boolean, nullable=False, server_default=text("false"))
    # Set when the source stops listing the account. The row and everything staged for it stay.
    unshared_at = Column(DateTime(timezone=True), nullable=True)


class FeedSyncRun(Base):
    __tablename__ = "feed_sync_run"
    __table_args__ = (
        CheckConstraint(f"result IS NULL OR {_in_sql('result', FEED_RUN_RESULTS)}", name="ck_feed_sync_run_result"),
        Index("ix_feed_sync_run_connection", "connection_id", "id"),
    )

    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("feed_connection.id"), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)
    start_cursor = Column(Text, nullable=True)
    end_cursor = Column(Text, nullable=True)  # set only when the run was applied
    pages = Column(Integer, nullable=False, server_default=text("0"))
    restarts = Column(Integer, nullable=False, server_default=text("0"))
    rows_added = Column(Integer, nullable=False, server_default=text("0"))
    rows_modified = Column(Integer, nullable=False, server_default=text("0"))
    rows_removed = Column(Integer, nullable=False, server_default=text("0"))
    # Rows of provider accounts that are not enabled: counted, not stored.
    rows_skipped = Column(Integer, nullable=False, server_default=text("0"))
    rows_unreadable = Column(Integer, nullable=False, server_default=text("0"))
    update_status = Column(String(40), nullable=True)
    result = Column(String(16), nullable=True)
    error_code = Column(String(64), nullable=True)
    # JSON list of the provider account ids this run stored rows for.
    requested_accounts = Column(Text, nullable=True)


class FeedSyncRaw(Base):
    __tablename__ = "feed_sync_raw"
    __table_args__ = (UniqueConstraint("run_id", "seq", name="uq_feed_sync_raw_run_seq"),)

    id = Column(Integer, primary_key=True)
    run_id = Column(Integer, ForeignKey("feed_sync_run.id", ondelete="CASCADE"), nullable=False)
    seq = Column(Integer, nullable=False)
    endpoint = Column(String(64), nullable=False)
    body = Column(Text, nullable=False)
    sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class FeedTransaction(Base, TimestampMixin):
    __tablename__ = "feed_transaction"
    __table_args__ = (
        UniqueConstraint("connection_id", "provider_transaction_id", name="uq_feed_transaction_provider_id"),
        CheckConstraint(_in_sql("state", FEED_TRANSACTION_STATES), name="ck_feed_transaction_state"),
        # A pending row is never tied to the ledger.
        CheckConstraint("pending = false OR ledger_entry_id IS NULL", name="ck_feed_transaction_pending_unlinked"),
        # State `pending` is exactly the rows that wait for the provider to post them.
        CheckConstraint("pending = (state = 'pending')", name="ck_feed_transaction_pending_state"),
        # A row in state `pending` is one the provider calls pending. The other way round does not hold: a linked
        # or decided row the provider turns pending again keeps its state and only `provider_pending` follows.
        CheckConstraint("pending = false OR provider_pending = true", name="ck_feed_transaction_provider_pending"),
        # Only a row the provider calls pending can have been replaced by a posted one.
        CheckConstraint(
            "superseded_by IS NULL OR provider_pending = true", name="ck_feed_transaction_superseded_pending"
        ),
        # Only a pending row, a review row, or a dated pre-live out_of_scope row may lack an amount, currency or date.
        CheckConstraint(
            "state IN ('pending', 'review') "
            "OR (state = 'out_of_scope' AND COALESCE(provider_date, authorized_date) IS NOT NULL) "
            "OR (amount IS NOT NULL AND currency IS NOT NULL AND provider_date IS NOT NULL)",
            name="ck_feed_transaction_complete",
        ),
        CheckConstraint(f"kind IS NULL OR {_in_sql('kind', FEED_TRANSACTION_KINDS)}", name="ck_feed_transaction_kind"),
        CheckConstraint(
            f"review_reason IS NULL OR {_in_sql('review_reason', FEED_REVIEW_REASONS)}",
            name="ck_feed_transaction_review_reason",
        ),
        Index("ix_feed_transaction_account_date", "provider_account_id", "provider_date"),
        Index("ix_feed_transaction_pending_link", "connection_id", "pending_transaction_id"),
        Index("ix_feed_transaction_ledger_entry", "ledger_entry_id"),
        Index("ix_feed_transaction_state_posted", "state", "posted_date"),
        # One-to-one claim per connection: two active linked rows in the same connection cannot claim one entry.
        Index(
            "ux_feed_transaction_connection_ledger_entry",
            "connection_id",
            "ledger_entry_id",
            unique=True,
            postgresql_where=text("ledger_entry_id IS NOT NULL AND state IN ('matched', 'created')"),
        ),
        Index(
            "ux_feed_transaction_book_credit_token",
            "book_credit_token",
            unique=True,
            postgresql_where=text("book_credit_token IS NOT NULL"),
        ),
    )

    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("feed_connection.id"), nullable=False)
    provider_transaction_id = Column(String(128), nullable=False)
    provider_account_id = Column(String(128), nullable=False)
    pending = Column(Boolean, nullable=False)
    # The provider's last word on whether the row is pending, whatever state the row is in here. A row the
    # provider calls pending is never the posted successor of another row.
    provider_pending = Column(Boolean, nullable=False)
    pending_transaction_id = Column(String(128), nullable=True)
    authorized_date = Column(Date, nullable=True)
    # The provider's own date: when a pending row occurred, when a posted row posted.
    provider_date = Column(Date, nullable=True)
    posted_date = Column(Date, nullable=True)  # provider_date of a posted row; NULL while pending
    # Ledger sign: a purchase is negative, like every ledger expense (the provider's sign is turned once, at the
    # adapter).
    amount = Column(Numeric(20, 4), nullable=True)
    currency = Column(String(8), nullable=True)
    merchant = Column(Text, nullable=True)
    description = Column(Text, nullable=True)
    provider_category = Column(String(96), nullable=True)
    provider_category_detail = Column(String(128), nullable=True)
    first_seen_run_id = Column(Integer, ForeignKey("feed_sync_run.id"), nullable=False)
    last_seen_run_id = Column(Integer, ForeignKey("feed_sync_run.id"), nullable=False)
    removed_at = Column(DateTime(timezone=True), nullable=True)
    # On a pending row: the posted row that took its place.
    superseded_by = Column(Integer, ForeignKey("feed_transaction.id"), nullable=True)
    state = Column(String(16), nullable=False)
    kind = Column(String(16), nullable=True)
    reason = Column(Text, nullable=True)
    review_reason = Column(String(32), nullable=True)
    # The ledger entry (or transfer leg) this row was matched to or created. No foreign key: deleting a ledger
    # entry must neither be blocked by a feed row nor silently rewrite one; the step that links rows checks it.
    ledger_entry_id = Column(Integer, nullable=True)
    # Non-claiming pointer to a similar ledger entry (e.g. near match or previously linked entry). No FK.
    hint_entry_id = Column(Integer, nullable=True)
    matched_at = Column(DateTime(timezone=True), nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    decided_by = Column(String(64), nullable=True)
    decision_note = Column(Text, nullable=True)
    change_before = Column(JSONB, nullable=True)
    book_credit_token = Column(String(64), nullable=True)
