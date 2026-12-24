"""M1 foundation hardening: account lifecycle, refresh-token rotation, password reset,
team assignment history, customer archiving, partial payments, safer FKs, query indexes.

Revision ID: 0004_m1_foundation
Revises: 0003_billing_and_complaints
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_m1_foundation"
down_revision: str | None = "0003_billing_and_complaints"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Customer deletes must never cascade into financial / complaint records.
_RESTRICTED_FKS = (
    ("invoices", "invoices_customer_id_fkey"),
    ("payments", "payments_customer_id_fkey"),
    ("complaints", "complaints_customer_id_fkey"),
)

# Indexes declared on the ORM models (index=True) that migrations 0002/0003 never created.
_MISSING_FK_INDEXES = (
    ("complaints", "customer_id"),
    ("complaints", "team_id"),
    ("complaints", "user_id"),
    ("expense_claims", "team_id"),
    ("expense_claims", "user_id"),
    ("follow_ups", "team_id"),
    ("invoice_items", "invoice_id"),
    ("invoices", "customer_id"),
    ("invoices", "team_id"),
    ("invoices", "user_id"),
    ("payments", "customer_id"),
    ("payments", "invoice_id"),
    ("payments", "team_id"),
    ("payments", "user_id"),
    ("sample_trials", "team_id"),
    ("sample_trials", "user_id"),
    ("visits", "customer_id"),
)


def upgrade() -> None:
    for table, column in _MISSING_FK_INDEXES:
        op.create_index(f"ix_{table}_{column}", table, [column])
    # users.email is already enforced by the unique index ix_users_email.
    op.drop_constraint("users_email_key", "users", type_="unique")

    # --- users: account lifecycle + login protection --------------------------------------
    user_status = sa.Enum("pending", "active", "rejected", name="user_status")
    user_status.create(op.get_bind(), checkfirst=True)
    op.add_column(
        "users",
        sa.Column(
            "status",
            sa.Enum("pending", "active", "rejected", name="user_status", create_type=False),
            nullable=False,
            server_default="active",
        ),
    )
    op.add_column("users", sa.Column("approved_by", sa.Uuid(), nullable=True))
    op.add_column("users", sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("rejection_reason", sa.String(255), nullable=True))
    op.add_column(
        "users",
        sa.Column("failed_login_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("users", sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "users", sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_foreign_key(
        "fk_users_approved_by", "users", "users", ["approved_by"], ["id"], ondelete="SET NULL"
    )
    op.create_index("ix_users_status", "users", ["status"])

    # --- refresh tokens ---------------------------------------------------------------------
    op.create_table(
        "refresh_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaced_by", sa.Uuid(), nullable=True),
        sa.Column("user_agent", sa.String(255), nullable=True),
        sa.Column("ip_address", sa.String(64), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"])

    # --- password reset tokens ---------------------------------------------------------------
    op.create_table(
        "password_reset_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_password_reset_tokens_user_id", "password_reset_tokens", ["user_id"])

    # --- team assignment history -----------------------------------------------------------
    op.create_table(
        "team_assignment_history",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("from_team_id", sa.Uuid(), nullable=True),
        sa.Column("to_team_id", sa.Uuid(), nullable=True),
        sa.Column("changed_by", sa.Uuid(), nullable=True),
        sa.Column("records_transferred", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["from_team_id"], ["teams.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["to_team_id"], ["teams.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["changed_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_team_assignment_history_user_id", "team_assignment_history", ["user_id"])

    # --- customers: archiving -----------------------------------------------------------------
    op.add_column("customers", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_customers_archived_at", "customers", ["archived_at"])

    # --- payments: partial collection -----------------------------------------------------------
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE payment_status ADD VALUE IF NOT EXISTS 'partial' AFTER 'pending'")

    # --- safer customer foreign keys ----------------------------------------------------------
    for table, fk_name in _RESTRICTED_FKS:
        op.drop_constraint(fk_name, table, type_="foreignkey")
        op.create_foreign_key(
            fk_name, table, "customers", ["customer_id"], ["id"], ondelete="RESTRICT"
        )


def downgrade() -> None:
    for table, fk_name in _RESTRICTED_FKS:
        op.drop_constraint(fk_name, table, type_="foreignkey")
        op.create_foreign_key(
            fk_name, table, "customers", ["customer_id"], ["id"], ondelete="CASCADE"
        )
    # PostgreSQL cannot drop a single enum value; 'partial' rows are mapped back to 'pending'.
    op.execute("UPDATE payments SET status = 'pending' WHERE status = 'partial'")

    op.drop_index("ix_customers_archived_at", table_name="customers")
    op.drop_column("customers", "archived_at")

    op.drop_index("ix_team_assignment_history_user_id", table_name="team_assignment_history")
    op.drop_table("team_assignment_history")
    op.drop_index("ix_password_reset_tokens_user_id", table_name="password_reset_tokens")
    op.drop_table("password_reset_tokens")
    op.drop_index("ix_refresh_tokens_user_id", table_name="refresh_tokens")
    op.drop_table("refresh_tokens")

    op.drop_index("ix_users_status", table_name="users")
    op.drop_constraint("fk_users_approved_by", "users", type_="foreignkey")
    for col in (
        "password_changed_at",
        "locked_until",
        "failed_login_attempts",
        "rejection_reason",
        "approved_at",
        "approved_by",
        "status",
    ):
        op.drop_column("users", col)
    sa.Enum(name="user_status").drop(op.get_bind(), checkfirst=True)

    op.create_unique_constraint("users_email_key", "users", ["email"])
    for table, column in reversed(_MISSING_FK_INDEXES):
        op.drop_index(f"ix_{table}_{column}", table_name=table)
