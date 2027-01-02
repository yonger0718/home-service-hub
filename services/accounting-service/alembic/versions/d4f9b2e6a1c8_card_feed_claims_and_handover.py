"""card_feed_claims_and_handover: add handover_date, resent_from_previous state, and per-card claim index

Adds nullable ``handover_date`` on ``feed_connection_account``, widens ``feed_transaction.state`` to
``VARCHAR(32)`` to add state ``resent_from_previous``, and replaces the per-connection unique claim index
``ux_feed_transaction_connection_ledger_entry`` with the per-entry unique claim index
``ux_feed_transaction_ledger_entry`` so a ledger entry cannot be claimed twice across connections mapped to the
same card (#650).

Upgrade precondition: the previous schema allowed the same ``ledger_entry_id`` to be actively claimed
(``state IN ('matched', 'created')``) by rows on different connections. ``upgrade()`` checks for any such
duplicates before creating ``ux_feed_transaction_ledger_entry`` and stops with a ``RuntimeError`` listing
the conflicting ``ledger_entry_id`` values and ``feed_transaction`` row ids. Manual fix: unlink (reopen) or
ignore all but one active ``feed_transaction`` row for each listed ``ledger_entry_id`` (so at most one row has
``ledger_entry_id = <id> AND state IN ('matched', 'created')``), then rerun ``alembic upgrade head``.

Downgrade precondition: ``downgrade()`` restores the narrower ``ck_feed_transaction_state`` check and
``VARCHAR(16)`` column width, and fails by design while any rows have ``state = 'resent_from_previous'``.
Before downgrading to ``c3e8a5f1d2b7``, clear or move those rows (for example
``UPDATE feed_transaction SET state = 'out_of_scope' WHERE state = 'resent_from_previous'``). Dropping
``feed_connection_account.handover_date`` discards stored handover dates.

Revision ID: d4f9b2e6a1c8
Revises: c3e8a5f1d2b7
Create Date: 2027-01-02 05:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "d4f9b2e6a1c8"
down_revision: Union[str, Sequence[str], None] = "c3e8a5f1d2b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _assert_no_duplicate_active_claims() -> None:
    bind = op.get_bind()
    duplicates = bind.execute(
        sa.text(
            """
            SELECT
                ledger_entry_id,
                array_agg(id ORDER BY id) AS row_ids,
                array_agg(connection_id ORDER BY id) AS connection_ids
            FROM feed_transaction
            WHERE ledger_entry_id IS NOT NULL
              AND state IN ('matched', 'created')
            GROUP BY ledger_entry_id
            HAVING count(*) > 1
            ORDER BY ledger_entry_id
            """
        )
    ).all()
    if duplicates:
        details = "; ".join(
            f"ledger_entry_id={entry_id} (rows: "
            + ", ".join(
                f"id={row_id} [connection_id={conn_id}]"
                for row_id, conn_id in zip(row_ids, conn_ids)
            )
            + ")"
            for entry_id, row_ids, conn_ids in duplicates
        )
        raise RuntimeError(
            f"cannot create ux_feed_transaction_ledger_entry: {len(duplicates)} duplicate active "
            f"claim(s) across connections: {details}. "
            "Unlink or ignore all but one feed_transaction row per ledger_entry_id, then rerun the upgrade."
        )


def upgrade() -> None:
    _assert_no_duplicate_active_claims()
    op.add_column("feed_connection_account", sa.Column("handover_date", sa.Date(), nullable=True))
    op.alter_column(
        "feed_transaction",
        "state",
        existing_type=sa.String(16),
        type_=sa.String(32),
        existing_nullable=False,
    )
    op.drop_constraint("ck_feed_transaction_state", "feed_transaction", type_="check")
    op.create_check_constraint(
        "ck_feed_transaction_state",
        "feed_transaction",
        "state IN ('pending', 'staged', 'matched', 'created', 'review', 'ignored', "
        "'out_of_scope', 'resent_from_previous')",
    )
    op.drop_index("ux_feed_transaction_connection_ledger_entry", table_name="feed_transaction")
    op.create_index(
        "ux_feed_transaction_ledger_entry",
        "feed_transaction",
        ["ledger_entry_id"],
        unique=True,
        postgresql_where=sa.text("ledger_entry_id IS NOT NULL AND state IN ('matched', 'created')"),
    )


def downgrade() -> None:
    op.drop_index("ux_feed_transaction_ledger_entry", table_name="feed_transaction")
    op.create_index(
        "ux_feed_transaction_connection_ledger_entry",
        "feed_transaction",
        ["connection_id", "ledger_entry_id"],
        unique=True,
        postgresql_where=sa.text("ledger_entry_id IS NOT NULL AND state IN ('matched', 'created')"),
    )
    op.drop_constraint("ck_feed_transaction_state", "feed_transaction", type_="check")
    op.create_check_constraint(
        "ck_feed_transaction_state",
        "feed_transaction",
        "state IN ('pending', 'staged', 'matched', 'created', 'review', 'ignored', 'out_of_scope')",
    )
    op.alter_column(
        "feed_transaction",
        "state",
        existing_type=sa.String(32),
        type_=sa.String(16),
        existing_nullable=False,
    )
    op.drop_column("feed_connection_account", "handover_date")
