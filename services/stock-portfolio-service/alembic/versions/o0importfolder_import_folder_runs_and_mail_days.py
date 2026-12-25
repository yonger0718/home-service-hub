"""Keep the runs of the import folder job and the days of the broker's trade mails."""

from alembic import op
import sqlalchemy as sa

revision = "o0importfolder"
down_revision = "n9importbatch"
branch_labels = None
depends_on = None

RUN = "broker_import_folder_run"
MAIL_DAY = "broker_import_mail_day"


def _bound_lock_wait(conn):
    """PostgreSQL: fail instead of queueing behind a long transaction (readers would pile up behind us)."""
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("SET LOCAL lock_timeout = '30s'"))


def upgrade():
    _bound_lock_wait(op.get_bind())
    op.create_table(
        RUN,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("broker", sa.String(length=32), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("error_kind", sa.String(length=40), nullable=True),
        sa.Column("files_seen", sa.Integer(), nullable=False),
        sa.Column("files_posted", sa.Integer(), nullable=False),
        sa.Column("files_known", sa.Integer(), nullable=False),
        sa.Column("files_skipped", sa.Integer(), nullable=False),
        sa.Column("files_failed", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("result IN ('ok', 'failed')", name="ck_broker_import_folder_run_result"),
    )
    op.create_table(
        MAIL_DAY,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("broker", sa.String(length=32), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("broker", "day", name="uq_broker_import_mail_day"),
    )


def downgrade():
    """Not guarded: a run is a status the next run replaces, and the job sends the mail days again on every run."""
    _bound_lock_wait(op.get_bind())
    op.drop_table(MAIL_DAY)
    op.drop_table(RUN)
