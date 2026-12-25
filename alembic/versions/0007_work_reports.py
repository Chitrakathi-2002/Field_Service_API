"""Automatic work reports, and one entry per collected payment.

``payments`` only knew the total collected and the last date, so a bill paid in two parts counted
completely on the day of the second part. ``payment_receipts`` keeps every part with its own day.
Past collections are taken over from the audit trail, and the stored daily numbers that depended
on them are corrected.

Revision ID: 0007_work_reports
Revises: 0006_premium_features
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.core.config import get_settings

revision: str = "0007_work_reports"
down_revision: str | None = "0006_premium_features"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FROM_AUDIT_TRAIL = """
INSERT INTO payment_receipts
    (id, payment_id, amount, received_at, collected_by, is_opening, created_at, updated_at)
SELECT gen_random_uuid(), p.id, CAST(a.new_values ->> 'amount' AS numeric(12, 2)),
       a.created_at, a.actor_user_id, false, a.created_at, a.created_at
FROM audit_logs a
JOIN payments p ON CAST(p.id AS text) = a.entity_id
WHERE a.action = 'PAYMENT_COLLECTED' AND a.entity_type = 'payment'
  AND a.new_values ->> 'amount' ~ '^[0-9]+([.][0-9]+)?$'
"""

# The payment is what counts: where the trail adds up to more, it is not used.
_DROP_CONTRADICTIONS = """
DELETE FROM payment_receipts r
USING payments p
WHERE p.id = r.payment_id
  AND p.collected_amount < (SELECT sum(x.amount) FROM payment_receipts x WHERE x.payment_id = p.id)
"""

# What the trail does not explain, as one entry, so that the parts always add up to the total.
_OPENING_ENTRIES = """
INSERT INTO payment_receipts
    (id, payment_id, amount, received_at, collected_by, is_opening, created_at, updated_at)
SELECT gen_random_uuid(), p.id, p.collected_amount - COALESCE(known.total, 0),
       COALESCE(known.first_at, p.collected_date, p.created_at), NULL, true, now(), now()
FROM payments p
LEFT JOIN (
    SELECT payment_id, sum(amount) AS total, min(received_at) AS first_at
    FROM payment_receipts GROUP BY payment_id
) known ON known.payment_id = p.id
WHERE p.collected_amount > COALESCE(known.total, 0)
"""

_STORED_COLLECTIONS = """
UPDATE daily_user_metrics m
SET collections = COALESCE((
    SELECT sum(r.amount)
    FROM payment_receipts r
    JOIN payments p ON p.id = r.payment_id
    WHERE p.user_id = m.user_id
      AND CAST(r.received_at AT TIME ZONE :zone AS date) = m.day
), 0)
"""

# Without a check-out the end of the work is not known. It used to count until midnight.
_STORED_DUTY = """
UPDATE daily_user_metrics m
SET duty_minutes = 0
FROM attendance a
WHERE a.user_id = m.user_id AND a.work_date = m.day
  AND a.check_in_at IS NOT NULL AND a.worked_minutes IS NULL
"""


def upgrade() -> None:
    op.create_table(
        "payment_receipts",
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("collected_by", sa.Uuid(), nullable=True),
        sa.Column("is_opening", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["collected_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_payment_receipts_payment_id", "payment_receipts", ["payment_id"])
    op.create_index("ix_payment_receipts_received_at", "payment_receipts", ["received_at"])
    op.create_table(
        "work_reports",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("period_type", sa.String(length=10), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("day_status", sa.String(length=20), nullable=True),
        sa.Column("rating", sa.String(length=20), nullable=True),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["reviewed_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "period_type", "period_start", name="uq_work_reports_user_period"
        ),
    )
    op.create_index(
        "ix_work_reports_period_team", "work_reports", ["period_type", "period_start", "team_id"]
    )

    for statement in (_FROM_AUDIT_TRAIL, _DROP_CONTRADICTIONS, _OPENING_ENTRIES):
        op.execute(statement)
    op.execute(
        sa.text(_STORED_COLLECTIONS).bindparams(
            sa.bindparam("zone", get_settings().business_timezone, sa.String())
        )
    )
    op.execute(_STORED_DUTY)


def downgrade() -> None:
    # The payments still hold their totals; only the split into parts is lost.
    op.drop_table("work_reports")
    op.drop_table("payment_receipts")
