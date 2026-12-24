"""Notification engine: one delivery path for reminders and alerts.

``notify()`` writes an inbox entry (deduplicated by ``dedupe_key``, so retries and concurrent
workers never send twice) and decides whether it should also be pushed: muted categories and
the daily cap keep it inbox-only, quiet hours delay the push. ``dispatch()`` (worker job, every
minute) sends due pushes through the configured push sender.

Push delivery: ``PUSH_PROVIDER=log`` (default) logs pushes for local dev/tests. Set
``PUSH_PROVIDER=fcm`` and ``FIREBASE_CREDENTIALS_PATH=/path/to/service-account.json`` to send
real pushes via Firebase Cloud Messaging.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_day_bounds_utc, business_today, utcnow
from app.core.config import settings as app_settings
from app.core.exceptions import NotFoundException
from app.models.notification import (
    DeviceToken,
    Notification,
    NotificationCategory,
    NotificationPreference,
    NotificationPriority,
)
from app.models.user import User
from app.services.settings_service import Settings, load_settings

logger = logging.getLogger(__name__)

GENERIC_TEXT = {
    NotificationCategory.FOLLOW_UPS.value: "You have a follow-up reminder",
    NotificationCategory.ATTENDANCE.value: "Attendance reminder",
    NotificationCategory.TARGETS.value: "Your target progress has been updated",
    NotificationCategory.LEADS.value: "A lead needs your attention",
    NotificationCategory.VISITS.value: "A visit needs your attention",
    NotificationCategory.EXPENSES.value: "An expense claim needs your attention",
    NotificationCategory.INVOICES.value: "A payment is overdue",
    NotificationCategory.ALERTS.value: "You have a new performance alert",
    NotificationCategory.SYSTEM.value: "You have a new notification",
}


@dataclass
class PushResult:
    ok: bool
    invalid_tokens: list[str] = field(default_factory=list)


class PushSender(Protocol):
    async def send(
        self, tokens: list[str], title: str, body: str, data: dict[str, str]
    ) -> bool | PushResult: ...


class LogPushSender:
    """Development sender: records what would be pushed."""

    async def send(
        self, tokens: list[str], title: str, body: str, data: dict[str, str]
    ) -> PushResult:
        logger.info(
            "Push (log sender)",
            extra={"event": "push.logged", "devices": len(tokens), "route": data.get("route")},
        )
        return PushResult(ok=True)


class FcmPushSender:
    """Firebase Cloud Messaging sender using firebase-admin."""

    _initialized = False

    def __init__(self, credentials_path: str | None = None) -> None:
        self.credentials_path = credentials_path

    def _ensure_app(self) -> Any:
        import firebase_admin
        from firebase_admin import credentials

        if not firebase_admin._apps:
            if self.credentials_path:
                cred = credentials.Certificate(self.credentials_path)
                firebase_admin.initialize_app(cred)
            else:
                firebase_admin.initialize_app()
        return firebase_admin.get_app()

    def _send_sync(
        self, tokens: list[str], title: str, body: str, data: dict[str, str]
    ) -> PushResult:
        from firebase_admin import messaging

        self._ensure_app()
        msg = messaging.MulticastMessage(
            tokens=tokens,
            notification=messaging.Notification(title=title, body=body),
            data={k: str(v) for k, v in data.items()},
            android=messaging.AndroidConfig(
                priority="high",
                notification=messaging.AndroidNotification(
                    channel_id="field_service_alerts",
                    sound="default",
                ),
            ),
            apns=messaging.APNSConfig(
                payload=messaging.APNSPayload(
                    aps=messaging.Aps(sound="default"),
                ),
            ),
        )
        batch = messaging.send_each_for_multicast(msg)
        invalid: list[str] = []
        for token, resp in zip(tokens, batch.responses, strict=False):
            if not resp.success and resp.exception is not None:
                exc_name = type(resp.exception).__name__.upper()
                code = str(getattr(resp.exception, "code", "") or "").upper()
                if (
                    isinstance(resp.exception, messaging.UnregisteredError)
                    or "UNREGISTERED" in exc_name
                    or "INVALID" in exc_name
                    or "INVALID" in code
                ):
                    invalid.append(token)
        return PushResult(ok=batch.success_count > 0, invalid_tokens=invalid)

    async def send(
        self, tokens: list[str], title: str, body: str, data: dict[str, str]
    ) -> PushResult:
        try:
            return await asyncio.to_thread(self._send_sync, tokens, title, body, data)
        except Exception:  # noqa: BLE001
            logger.exception("FCM multicast send failed", extra={"event": "push.fcm_error"})
            return PushResult(ok=False)


def push_sender() -> PushSender:
    if app_settings.push_provider == "fcm":
        return FcmPushSender(credentials_path=app_settings.firebase_credentials_path)
    return LogPushSender()


def quiet_until(now: datetime, s: Settings) -> datetime | None:
    """End of the current quiet period (UTC), or None if it is not quiet now."""
    local = now.astimezone(app_settings.tz)
    start, end = s.get_time("notifications.quiet_start"), s.get_time("notifications.quiet_end")
    t = local.time()
    if start == end:
        return None
    wraps = start > end
    inside = (t >= start or t < end) if wraps else (start <= t < end)
    if not inside:
        return None
    end_day = local.date()
    if wraps and t >= start:
        end_day = end_day + timedelta(days=1)
    return datetime.combine(end_day, end, tzinfo=app_settings.tz).astimezone(
        now.tzinfo or local.tzinfo
    )


class NotificationService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None) -> None:
        self.session = session
        self._settings = settings

    async def settings(self) -> Settings:
        if self._settings is None:
            self._settings = await load_settings(self.session)
        return self._settings

    async def notify(
        self,
        *,
        user_id: UUID,
        category: str,
        rule_key: str,
        title: str,
        body: str,
        dedupe_key: str,
        entity_type: str | None = None,
        entity_id: str | None = None,
        route: str | None = None,
        priority: str = NotificationPriority.NORMAL.value,
        now: datetime | None = None,
    ) -> Notification | None:
        """Create one notification. Returns None when the rule is off or it already exists."""
        s = await self.settings()
        if not s.as_dict().get(f"notifications.rule.{rule_key}", True):
            return None
        exists = (
            await self.session.execute(
                select(Notification.id).where(Notification.dedupe_key == dedupe_key)
            )
        ).first()
        if exists is not None:
            return None
        now = now or utcnow()
        urgent = priority == NotificationPriority.URGENT.value
        push_state = "pending"
        deliver_after = now
        if not urgent:
            muted = (
                await self.session.execute(
                    select(NotificationPreference.muted).where(
                        NotificationPreference.user_id == user_id,
                        NotificationPreference.category == category,
                    )
                )
            ).scalar_one_or_none()
            start, end = business_day_bounds_utc(business_today())
            pushed_today = int(
                (
                    await self.session.execute(
                        select(func.count(Notification.id)).where(
                            Notification.user_id == user_id,
                            Notification.created_at >= start,
                            Notification.created_at < end,
                            Notification.push_state.in_(["pending", "sent", "no_device"]),
                            Notification.priority != NotificationPriority.URGENT.value,
                        )
                    )
                ).scalar_one()
            )
            if muted:
                push_state = "suppressed"
            elif pushed_today >= s["notifications.daily_cap"]:
                push_state = "suppressed"
            else:
                deliver_after = quiet_until(now, s) or now
        row = Notification(
            user_id=user_id,
            category=category,
            rule_key=rule_key,
            priority=priority,
            title=title[:200],
            body=body,
            entity_type=entity_type,
            entity_id=entity_id,
            route=route,
            dedupe_key=dedupe_key[:200],
            deliver_after=deliver_after,
            push_state=push_state,
        )
        # dedupe_key is unique: if another worker inserted it in the meantime, the flush fails,
        # the job is retried, and the existence check above skips it the second time.
        self.session.add(row)
        await self.session.flush()
        return row

    async def dispatch(self, *, sender: PushSender | None = None, limit: int = 200) -> int:
        """Send due pushes. Each notification is pushed at most once."""
        sender = sender or push_sender()
        s = await self.settings()
        now = utcnow()
        due = (
            (
                await self.session.execute(
                    select(Notification)
                    .where(Notification.push_state == "pending", Notification.deliver_after <= now)
                    .order_by(Notification.deliver_after)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            )
            .scalars()
            .all()
        )
        sent = 0
        for n in due:
            tokens = (
                (
                    await self.session.execute(
                        select(DeviceToken.token).where(DeviceToken.user_id == n.user_id)
                    )
                )
                .scalars()
                .all()
            )
            if not tokens:
                n.push_state = "no_device"
                n.delivered_at = now
                continue
            private = s["notifications.private_lock_screen"]
            title = "Field Service" if private else n.title
            body = (
                GENERIC_TEXT.get(n.category, "You have a new notification") if private else n.body
            )
            raw = await sender.send(
                list(tokens),
                title,
                body,
                {
                    "route": n.route or "/notifications",
                    "id": str(n.id),
                    "category": n.category,
                    "priority": n.priority,
                },
            )
            result = raw if isinstance(raw, PushResult) else PushResult(ok=bool(raw))
            if result.invalid_tokens:
                await self.session.execute(
                    delete(DeviceToken).where(DeviceToken.token.in_(result.invalid_tokens))
                )
            n.push_state = "sent" if result.ok else "failed"
            n.delivered_at = now
            sent += int(result.ok)
        await self.session.commit()
        return sent

    # ------------------------------------------------------------------ inbox API
    async def inbox(
        self, *, user: User, unread_only: bool, page: int, page_size: int
    ) -> tuple[list[Notification], int, int]:
        base = select(Notification).where(Notification.user_id == user.id)
        if unread_only:
            base = base.where(Notification.read_at.is_(None))
        total = int(
            (
                await self.session.execute(select(func.count()).select_from(base.subquery()))
            ).scalar_one()
        )
        rows = (
            (
                await self.session.execute(
                    base.order_by(Notification.created_at.desc(), Notification.id)
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )
        unread = int(
            (
                await self.session.execute(
                    select(func.count(Notification.id)).where(
                        Notification.user_id == user.id, Notification.read_at.is_(None)
                    )
                )
            ).scalar_one()
        )
        return list(rows), total, unread

    async def mark_read(self, *, user: User, notification_id: UUID) -> Notification:
        row = await self.session.get(Notification, notification_id)
        if row is None or row.user_id != user.id:
            raise NotFoundException("Notification not found", code="NOTIFICATION_NOT_FOUND")
        if row.read_at is None:
            row.read_at = utcnow()
            await self.session.commit()
        return row

    async def mark_all_read(self, *, user: User) -> int:
        result = await self.session.execute(
            update(Notification)
            .where(Notification.user_id == user.id, Notification.read_at.is_(None))
            .values(read_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        await self.session.commit()
        return result.rowcount or 0

    async def preferences(self, *, user: User) -> list[dict[str, Any]]:
        rows = {
            p.category: p.muted
            for p in (
                await self.session.execute(
                    select(NotificationPreference).where(NotificationPreference.user_id == user.id)
                )
            ).scalars()
        }
        return [
            {"category": c.value, "muted": rows.get(c.value, False)}
            for c in NotificationCategory
            if c != NotificationCategory.SYSTEM
        ]

    async def set_preferences(
        self, *, user: User, changes: dict[str, bool]
    ) -> list[dict[str, Any]]:
        valid = {c.value for c in NotificationCategory}
        for category, muted in changes.items():
            if category not in valid:
                continue
            row = (
                await self.session.execute(
                    select(NotificationPreference).where(
                        NotificationPreference.user_id == user.id,
                        NotificationPreference.category == category,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                self.session.add(
                    NotificationPreference(user_id=user.id, category=category, muted=muted)
                )
            else:
                row.muted = muted
        await self.session.commit()
        return await self.preferences(user=user)

    async def register_device(self, *, user: User, token: str, platform: str) -> None:
        row = (
            await self.session.execute(select(DeviceToken).where(DeviceToken.token == token))
        ).scalar_one_or_none()
        now = utcnow()
        if row is None:
            self.session.add(
                DeviceToken(user_id=user.id, token=token, platform=platform, last_seen_at=now)
            )
        else:
            row.user_id = user.id  # a shared phone now belongs to whoever signed in last
            row.platform = platform
            row.last_seen_at = now
        await self.session.commit()

    async def unregister_device(self, *, user: User, token: str) -> None:
        row = (
            await self.session.execute(
                select(DeviceToken).where(
                    DeviceToken.token == token, DeviceToken.user_id == user.id
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            await self.session.delete(row)
            await self.session.commit()
