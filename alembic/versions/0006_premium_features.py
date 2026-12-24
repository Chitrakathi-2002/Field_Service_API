"""Premium features: geofencing, attendance & location history, notifications, targets,
daily metrics, performance alerts, forecasting, lead scoring, duplicate detection and an
append-only audit trail.

Revision ID: 0006_premium_features
Revises: 0005_background_jobs
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import context, op

revision: str = "0006_premium_features"
down_revision: str | None = "0005_background_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Parents before children (as created below).
NEW_TABLES = [
    "forecast_snapshots",
    "holidays",
    "app_settings",
    "attendance",
    "daily_routes",
    "daily_user_metrics",
    "device_tokens",
    "location_consents",
    "location_pings",
    "notification_preferences",
    "notifications",
    "performance_alerts",
    "sales_targets",
    "target_revisions",
    "geofence_events",
]

# The audit trail is append-only on PostgreSQL. Retention clean-up (and a deliberate repair)
# sets ``app.audit_maintenance = on`` for its own transaction. Deleting a user may still null
# the actor reference (FK ON DELETE SET NULL), but nothing else about an entry can change.
_AUDIT_GUARD_FN = """
CREATE OR REPLACE FUNCTION audit_logs_append_only() RETURNS trigger AS $$
BEGIN
    IF current_setting('app.audit_maintenance', true) = 'on' THEN
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.actor_user_id IS NULL
       AND (to_jsonb(NEW) - 'actor_user_id') = (to_jsonb(OLD) - 'actor_user_id') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'audit_logs is append-only (% refused)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;
"""

_AUDIT_GUARD_TRIGGER = """
CREATE TRIGGER audit_logs_append_only
BEFORE UPDATE OR DELETE ON audit_logs
FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only();
"""

_NON_DIGIT = re.compile(r"\D")


def _normalize_mobile(raw: str | None) -> str | None:
    """Frozen copy of app.core.text_match.normalize_mobile as of this migration."""
    if not raw:
        return None
    has_plus = raw.strip().startswith("+")
    digits = _NON_DIGIT.sub("", raw)
    if not digits:
        return None
    if has_plus:
        return f"+{digits}" if 8 <= len(digits) <= 15 else None
    if digits.startswith("00"):
        digits = digits[2:]
        return f"+{digits}" if 8 <= len(digits) <= 15 else None
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"+91{digits}"
    if len(digits) == 12 and digits.startswith("91"):
        return f"+{digits}"
    return f"+{digits}" if 8 <= len(digits) <= 15 else None


def upgrade() -> None:
    # --- new tables -------------------------------------------------------------------------
    op.create_table(
        "forecast_snapshots",
        sa.Column("scope_key", sa.String(length=60), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("method", sa.String(length=30), nullable=False),
        sa.Column("predicted", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("actual", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scope_key", "period_start", "method", name="uq_forecast_snapshots"),
    )
    op.create_table(
        "holidays",
        sa.Column("holiday_date", sa.Date(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("holiday_date"),
    )
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_table(
        "attendance",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("work_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("check_in_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("check_in_lat", sa.Float(), nullable=True),
        sa.Column("check_in_lng", sa.Float(), nullable=True),
        sa.Column("check_in_accuracy_m", sa.Float(), nullable=True),
        sa.Column("check_out_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("check_out_lat", sa.Float(), nullable=True),
        sa.Column("check_out_lng", sa.Float(), nullable=True),
        sa.Column("late_minutes", sa.Integer(), nullable=False),
        sa.Column("worked_minutes", sa.Integer(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("marked_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["marked_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "work_date", name="uq_attendance_user_day"),
    )
    op.create_index(("ix_attendance_team_id"), "attendance", ["team_id"], unique=False)
    op.create_index(("ix_attendance_user_id"), "attendance", ["user_id"], unique=False)
    op.create_index(("ix_attendance_work_date"), "attendance", ["work_date"], unique=False)
    op.create_table(
        "daily_routes",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("route_date", sa.Date(), nullable=False),
        sa.Column("points", sa.JSON(), nullable=False),
        sa.Column("stops", sa.JSON(), nullable=False),
        sa.Column("gaps", sa.JSON(), nullable=False),
        sa.Column("distance_m", sa.Float(), nullable=False),
        sa.Column("ping_count", sa.Integer(), nullable=False),
        sa.Column("first_fix_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_fix_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "route_date", name="uq_daily_routes_user_day"),
    )
    op.create_index(("ix_daily_routes_user_id"), "daily_routes", ["user_id"], unique=False)
    op.create_table(
        "daily_user_metrics",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("visits", sa.Integer(), nullable=False),
        sa.Column("verified_visits", sa.Integer(), nullable=False),
        sa.Column("new_customers", sa.Integer(), nullable=False),
        sa.Column("leads_created", sa.Integer(), nullable=False),
        sa.Column("leads_won", sa.Integer(), nullable=False),
        sa.Column("leads_lost", sa.Integer(), nullable=False),
        sa.Column("pipeline_value", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("revenue_invoiced", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("collections", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("followups_done", sa.Integer(), nullable=False),
        sa.Column("followups_overdue", sa.Integer(), nullable=False),
        sa.Column("distance_km", sa.Float(), nullable=False),
        sa.Column("duty_minutes", sa.Integer(), nullable=False),
        sa.Column("late_minutes", sa.Integer(), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "day"),
    )
    op.create_index(
        ("ix_daily_user_metrics_team_id"), "daily_user_metrics", ["team_id"], unique=False
    )
    op.create_table(
        "device_tokens",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token", sa.Text(), nullable=False),
        sa.Column("platform", sa.String(length=20), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token"),
    )
    op.create_index(("ix_device_tokens_user_id"), "device_tokens", ["user_id"], unique=False)
    op.create_table(
        "location_consents",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("policy_version", sa.String(length=20), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        ("ix_location_consents_user_id"), "location_consents", ["user_id"], unique=False
    )
    op.create_table(
        "location_pings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("accuracy_m", sa.Float(), nullable=True),
        sa.Column("speed_mps", sa.Float(), nullable=True),
        sa.Column("battery_pct", sa.Integer(), nullable=True),
        sa.Column("is_mocked", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "recorded_at", name="uq_location_pings_user_time"),
    )
    op.create_index(("ix_location_pings_team_id"), "location_pings", ["team_id"], unique=False)
    op.create_index(
        "ix_location_pings_user_time", "location_pings", ["user_id", "recorded_at"], unique=False
    )
    op.create_table(
        "notification_preferences",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("category", sa.String(length=30), nullable=False),
        sa.Column("muted", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "category", name="uq_notification_preferences_user_category"
        ),
    )
    op.create_table(
        "notifications",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("category", sa.String(length=30), nullable=False),
        sa.Column("rule_key", sa.String(length=50), nullable=False),
        sa.Column("priority", sa.String(length=10), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.String(length=40), nullable=True),
        sa.Column("entity_id", sa.String(length=64), nullable=True),
        sa.Column("route", sa.String(length=200), nullable=True),
        sa.Column("dedupe_key", sa.String(length=200), nullable=False),
        sa.Column("deliver_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("push_state", sa.String(length=20), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedupe_key"),
    )
    op.create_index(("ix_notifications_push_state"), "notifications", ["push_state"], unique=False)
    op.create_index(
        "ix_notifications_user_created", "notifications", ["user_id", "created_at"], unique=False
    )
    op.create_table(
        "performance_alerts",
        sa.Column("rule_key", sa.String(length=50), nullable=False),
        sa.Column("subject_user_id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("metric_value", sa.Float(), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("baseline", sa.Float(), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_by", sa.Uuid(), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["acknowledged_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["subject_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "rule_key", "subject_user_id", "period_start", name="uq_performance_alerts_period"
        ),
    )
    op.create_index(
        ("ix_performance_alerts_rule_key"), "performance_alerts", ["rule_key"], unique=False
    )
    op.create_index(
        ("ix_performance_alerts_status"), "performance_alerts", ["status"], unique=False
    )
    op.create_index(
        ("ix_performance_alerts_subject_user_id"),
        "performance_alerts",
        ["subject_user_id"],
        unique=False,
    )
    op.create_index(
        ("ix_performance_alerts_team_id"), "performance_alerts", ["team_id"], unique=False
    )
    op.create_table(
        "sales_targets",
        sa.Column("period_type", sa.String(length=10), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("owner_key", sa.String(length=60), nullable=False),
        sa.Column("metric", sa.String(length=30), nullable=False),
        sa.Column("target_value", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("parent_target_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["parent_target_id"], ["sales_targets.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "period_type", "period_start", "owner_key", "metric", name="uq_sales_targets_owner"
        ),
    )
    op.create_index(
        ("ix_sales_targets_period_start"), "sales_targets", ["period_start"], unique=False
    )
    op.create_index(("ix_sales_targets_team_id"), "sales_targets", ["team_id"], unique=False)
    op.create_index(("ix_sales_targets_user_id"), "sales_targets", ["user_id"], unique=False)
    op.create_table(
        "target_revisions",
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("old_value", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("new_value", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("changed_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["changed_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["target_id"], ["sales_targets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        ("ix_target_revisions_target_id"), "target_revisions", ["target_id"], unique=False
    )
    op.create_table(
        "geofence_events",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("visit_id", sa.Uuid(), nullable=True),
        sa.Column("entered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_estimated", sa.Boolean(), nullable=False),
        sa.Column("last_inside_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dwell_seconds", sa.Integer(), nullable=True),
        sa.Column("is_pass_by", sa.Boolean(), nullable=False),
        sa.Column("min_distance_m", sa.Float(), nullable=False),
        sa.Column("best_accuracy_m", sa.Float(), nullable=True),
        sa.Column("is_mocked", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["visit_id"], ["visits.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        ("ix_geofence_events_customer_id"), "geofence_events", ["customer_id"], unique=False
    )
    op.create_index(("ix_geofence_events_team_id"), "geofence_events", ["team_id"], unique=False)
    op.create_index(
        "ix_geofence_events_user_entered",
        "geofence_events",
        ["user_id", "entered_at"],
        unique=False,
    )

    # --- customers: location, geofence radius, duplicate detection, merges -----------------
    op.add_column("customers", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("customers", sa.Column("longitude", sa.Float(), nullable=True))
    op.add_column("customers", sa.Column("geofence_radius_m", sa.Integer(), nullable=True))
    op.add_column("customers", sa.Column("normalized_mobile", sa.String(20), nullable=True))
    op.add_column("customers", sa.Column("merged_into_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_customers_merged_into_id",
        "customers",
        "customers",
        ["merged_into_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_customers_normalized_mobile", "customers", ["normalized_mobile"])
    bind = op.get_bind()
    customers = sa.table(
        "customers",
        sa.column("id", sa.Uuid()),
        sa.column("mobile", sa.String()),
        sa.column("normalized_mobile", sa.String()),
    )
    rows = (
        []
        if context.is_offline_mode()
        else bind.execute(sa.select(customers.c.id, customers.c.mobile)).all()
    )
    for row in rows:
        normalized = _normalize_mobile(row.mobile)
        if normalized:
            bind.execute(
                customers.update()
                .where(customers.c.id == row.id)
                .values(normalized_mobile=normalized)
            )

    # --- leads: scoring inputs and the stored score ------------------------------------------
    op.add_column("leads", sa.Column("source", sa.String(50), nullable=True))
    op.add_column("leads", sa.Column("expected_close_date", sa.Date(), nullable=True))
    op.add_column("leads", sa.Column("stage_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("leads", sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("leads", sa.Column("score", sa.Integer(), nullable=True))
    op.add_column("leads", sa.Column("score_band", sa.String(10), nullable=True))
    op.add_column("leads", sa.Column("score_factors", sa.JSON(), nullable=True))
    op.add_column(
        "leads", sa.Column("score_computed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index("ix_leads_score", "leads", ["score"])
    # Best available history for existing leads; the nightly job computes their scores.
    op.execute("UPDATE leads SET stage_changed_at = updated_at, last_activity_at = updated_at")

    # --- visits: geofence verification ---------------------------------------------------------
    op.add_column("visits", sa.Column("location_accuracy_m", sa.Float(), nullable=True))
    op.add_column(
        "visits",
        sa.Column("is_mocked", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("visits", sa.Column("distance_from_customer_m", sa.Float(), nullable=True))
    op.add_column("visits", sa.Column("verification_status", sa.String(30), nullable=True))

    # --- follow-ups: may belong to a lead instead of a customer; completion outcome ----------
    op.add_column("follow_ups", sa.Column("lead_id", sa.Uuid(), nullable=True))
    op.add_column(
        "follow_ups", sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("follow_ups", sa.Column("outcome", sa.Text(), nullable=True))
    op.create_foreign_key(
        "fk_follow_ups_lead_id", "follow_ups", "leads", ["lead_id"], ["id"], ondelete="CASCADE"
    )
    op.alter_column("follow_ups", "customer_id", existing_type=sa.Uuid(), nullable=True)
    op.create_check_constraint(
        "ck_follow_ups_one_target",
        "follow_ups",
        "(customer_id IS NOT NULL) <> (lead_id IS NOT NULL)",
    )
    op.create_index("ix_follow_ups_lead_id", "follow_ups", ["lead_id"])
    op.create_index(
        "ix_follow_ups_assignee_due",
        "follow_ups",
        ["assigned_to_user_id", "scheduled_date", "status"],
    )

    # --- audit trail: query indexes and append-only guard --------------------------------------
    op.create_index(
        "ix_audit_logs_entity", "audit_logs", ["entity_type", "entity_id", "created_at"]
    )
    op.create_index("ix_audit_logs_actor_created", "audit_logs", ["actor_user_id", "created_at"])
    if bind.dialect.name == "postgresql":
        op.execute(_AUDIT_GUARD_FN)
        op.execute(_AUDIT_GUARD_TRIGGER)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS audit_logs_append_only ON audit_logs")
        op.execute("DROP FUNCTION IF EXISTS audit_logs_append_only()")
    op.drop_index("ix_audit_logs_actor_created", table_name="audit_logs")
    op.drop_index("ix_audit_logs_entity", table_name="audit_logs")

    op.drop_index("ix_follow_ups_assignee_due", table_name="follow_ups")
    op.drop_index("ix_follow_ups_lead_id", table_name="follow_ups")
    op.drop_constraint("ck_follow_ups_one_target", "follow_ups", type_="check")
    # Lead follow-ups have no customer and cannot exist in the old schema.
    op.execute("DELETE FROM follow_ups WHERE customer_id IS NULL")
    op.alter_column("follow_ups", "customer_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_constraint("fk_follow_ups_lead_id", "follow_ups", type_="foreignkey")
    for col in ("outcome", "completed_at", "lead_id"):
        op.drop_column("follow_ups", col)

    for col in (
        "verification_status",
        "distance_from_customer_m",
        "is_mocked",
        "location_accuracy_m",
    ):
        op.drop_column("visits", col)

    op.drop_index("ix_leads_score", table_name="leads")
    for col in (
        "score_computed_at",
        "score_factors",
        "score_band",
        "score",
        "last_activity_at",
        "stage_changed_at",
        "expected_close_date",
        "source",
    ):
        op.drop_column("leads", col)

    op.drop_index("ix_customers_normalized_mobile", table_name="customers")
    op.drop_constraint("fk_customers_merged_into_id", "customers", type_="foreignkey")
    for col in (
        "merged_into_id",
        "normalized_mobile",
        "geofence_radius_m",
        "longitude",
        "latitude",
    ):
        op.drop_column("customers", col)

    # Children first; their indexes go with them.
    for table in reversed(NEW_TABLES):
        op.drop_table(table)
