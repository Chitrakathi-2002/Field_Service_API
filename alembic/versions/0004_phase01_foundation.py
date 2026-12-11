"""phase 01 foundation: roles, users, assignments, sessions, customers

Revision ID: 0004_phase01_foundation
Revises: 0003_billing_and_complaints
Create Date: 2026-12-10
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa

from alembic import op

revision: str = "0004_phase01_foundation"
down_revision: str | None = "0003_billing_and_complaints"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "roles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("role_name", sa.String(length=50), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("role_name"),
    )

    now = datetime.now(UTC)
    roles_table = sa.table(
        "roles",
        sa.column("id", sa.Uuid()),
        sa.column("role_name", sa.String()),
        sa.column("description", sa.String()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    op.bulk_insert(
        roles_table,
        [
            {
                "id": uuid4(),
                "role_name": "SALES_ADMINISTRATOR",
                "description": (
                    "Highest-level role managing supervisors, executives, and assignments."
                ),
                "created_at": now,
            },
            {
                "id": uuid4(),
                "role_name": "SALES_SUPERVISOR",
                "description": (
                    "Monitors assigned team of field sales executives and team customers."
                ),
                "created_at": now,
            },
            {
                "id": uuid4(),
                "role_name": "FIELD_SALES_EXECUTIVE",
                "description": "Creates and manages their own field customers.",
                "created_at": now,
            },
        ],
    )

    # Update users table for Phase 01 normalized schema
    op.add_column("users", sa.Column("full_name", sa.String(length=150), nullable=True))
    op.add_column("users", sa.Column("mobile_number", sa.String(length=20), nullable=True))
    op.add_column("users", sa.Column("role_id", sa.Uuid(), nullable=True))
    op.add_column(
        "users",
        sa.Column("account_status", sa.String(length=20), nullable=True, server_default="ACTIVE"),
    )

    op.execute(
        """
        UPDATE users
        SET full_name = COALESCE(full_name, name),
            mobile_number = COALESCE(mobile_number, mobile),
            account_status = CASE WHEN is_active THEN 'ACTIVE' ELSE 'INACTIVE' END,
            role_id = (
                SELECT r.id FROM roles r
                WHERE r.role_name = CASE LOWER(CAST(users.role AS VARCHAR))
                    WHEN 'sales_administrator' THEN 'SALES_ADMINISTRATOR'
                    WHEN 'sales_supervisor' THEN 'SALES_SUPERVISOR'
                    ELSE 'FIELD_SALES_EXECUTIVE'
                END
            )
        """
    )

    op.alter_column("users", "full_name", nullable=False)
    op.alter_column("users", "mobile_number", nullable=False)
    op.alter_column("users", "role_id", nullable=False)
    op.alter_column("users", "account_status", nullable=False)
    op.alter_column("users", "name", nullable=True)
    op.alter_column("users", "mobile", nullable=True)
    op.alter_column("users", "role", nullable=True)
    op.alter_column("users", "is_active", nullable=True)

    op.create_foreign_key(
        "fk_users_role_id",
        "users",
        "roles",
        ["role_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_users_mobile_number", "users", ["mobile_number"], unique=True)
    op.create_index("ix_users_role_id", "users", ["role_id"], unique=False)

    # Create supervisor_executive_assignments table with single-active-assignment constraint
    op.create_table(
        "supervisor_executive_assignments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("supervisor_id", sa.Uuid(), nullable=False),
        sa.Column("executive_id", sa.Uuid(), nullable=False),
        sa.Column("assigned_by", sa.Uuid(), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_end_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "assignment_status", sa.String(length=20), nullable=False, server_default="ACTIVE"
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["assigned_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["executive_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["supervisor_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_supervisor_executive_assignments_supervisor_id",
        "supervisor_executive_assignments",
        ["supervisor_id"],
    )
    op.create_index(
        "ix_supervisor_executive_assignments_executive_id",
        "supervisor_executive_assignments",
        ["executive_id"],
    )
    op.create_index(
        "uq_active_executive_assignment",
        "supervisor_executive_assignments",
        ["executive_id"],
        unique=True,
        postgresql_where=sa.text("assignment_status = 'ACTIVE'"),
        sqlite_where=sa.text("assignment_status = 'ACTIVE'"),
    )

    # Create user_sessions table for revocable tokens / logout
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("refresh_token_jti", sa.String(length=64), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("refresh_token_jti"),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])

    # Update customers table for Phase 01
    op.add_column("customers", sa.Column("customer_name", sa.String(length=150), nullable=True))
    op.add_column("customers", sa.Column("mobile_number", sa.String(length=20), nullable=True))
    op.add_column("customers", sa.Column("address", sa.String(length=255), nullable=True))
    op.add_column(
        "customers", sa.Column("created_by_executive_id", sa.Uuid(), nullable=True)
    )
    op.add_column("customers", sa.Column("supervisor_id", sa.Uuid(), nullable=True))

    op.execute(
        """
        UPDATE customers
        SET customer_name = COALESCE(customer_name, company_name, contact_person),
            mobile_number = COALESCE(mobile_number, mobile),
            address = COALESCE(address, location),
            created_by_executive_id = COALESCE(created_by_executive_id, assigned_user_id)
        """
    )

    op.alter_column("customers", "customer_name", nullable=False)
    op.alter_column("customers", "mobile_number", nullable=False)
    op.alter_column("customers", "company_name", nullable=True)
    op.alter_column("customers", "contact_person", nullable=True)
    op.alter_column("customers", "mobile", nullable=True)
    op.alter_column("customers", "segment", nullable=True)
    op.alter_column("customers", "location", nullable=True)
    op.alter_column("customers", "city", nullable=True)

    op.create_foreign_key(
        "fk_customers_created_by_executive_id",
        "customers",
        "users",
        ["created_by_executive_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_customers_supervisor_id",
        "customers",
        "users",
        ["supervisor_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_customers_mobile_number", "customers", ["mobile_number"])
    op.create_index(
        "ix_customers_created_by_executive_id", "customers", ["created_by_executive_id"]
    )
    op.create_index("ix_customers_supervisor_id", "customers", ["supervisor_id"])


def downgrade() -> None:
    op.drop_index("ix_customers_supervisor_id", table_name="customers")
    op.drop_index("ix_customers_created_by_executive_id", table_name="customers")
    op.drop_index("ix_customers_mobile_number", table_name="customers")
    op.drop_constraint("fk_customers_supervisor_id", "customers", type_="foreignkey")
    op.drop_constraint("fk_customers_created_by_executive_id", "customers", type_="foreignkey")
    op.drop_column("customers", "supervisor_id")
    op.drop_column("customers", "created_by_executive_id")
    op.drop_column("customers", "address")
    op.drop_column("customers", "mobile_number")
    op.drop_column("customers", "customer_name")

    op.drop_index("ix_user_sessions_user_id", table_name="user_sessions")
    op.drop_table("user_sessions")

    op.drop_index(
        "uq_active_executive_assignment", table_name="supervisor_executive_assignments"
    )
    op.drop_index(
        "ix_supervisor_executive_assignments_executive_id",
        table_name="supervisor_executive_assignments",
    )
    op.drop_index(
        "ix_supervisor_executive_assignments_supervisor_id",
        table_name="supervisor_executive_assignments",
    )
    op.drop_table("supervisor_executive_assignments")

    op.drop_index("ix_users_role_id", table_name="users")
    op.drop_index("ix_users_mobile_number", table_name="users")
    op.drop_constraint("fk_users_role_id", "users", type_="foreignkey")
    op.drop_column("users", "account_status")
    op.drop_column("users", "role_id")
    op.drop_column("users", "mobile_number")
    op.drop_column("users", "full_name")

    op.drop_table("roles")
