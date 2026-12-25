"""Unit tests for Firebase Cloud Messaging push sender and dead-token cleanup."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from firebase_admin import messaging
from sqlalchemy import select

from app.core.security import hash_password
from app.models.notification import DeviceToken, Notification
from app.models.user import User, UserRole
from app.services.notification_service import (
    FcmPushSender,
    LogPushSender,
    NotificationService,
    PushResult,
    push_sender,
)


def test_push_sender_factory_switches_on_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import notification_service as ns

    monkeypatch.setattr(ns.app_settings, "push_provider", "log")
    assert isinstance(push_sender(), LogPushSender)

    monkeypatch.setattr(ns.app_settings, "push_provider", "fcm")
    monkeypatch.setattr(ns.app_settings, "firebase_credentials_path", "/tmp/sa.json")
    sender = push_sender()
    assert isinstance(sender, FcmPushSender)
    assert sender.credentials_path == "/tmp/sa.json"


async def test_fcm_sender_success_and_invalid_token_detection() -> None:
    sender = FcmPushSender()
    fake_responses = [
        SimpleNamespace(success=True, exception=None),
        SimpleNamespace(success=False, exception=messaging.UnregisteredError("not registered")),
    ]
    fake_batch = SimpleNamespace(success_count=1, responses=fake_responses)

    with (
        patch.object(sender, "_ensure_app", return_value=object()),
        patch(
            "firebase_admin.messaging.send_each_for_multicast", return_value=fake_batch
        ) as mock_send,
    ):
        res = await sender.send(
            ["tok-good", "tok-dead"],
            "Title",
            "Body",
            {"route": "/alerts", "id": "123"},
        )

    assert isinstance(res, PushResult)
    assert res.ok is True
    assert res.invalid_tokens == ["tok-dead"]
    mock_send.assert_called_once()


async def test_dispatch_removes_invalid_device_tokens(
    db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import notification_service as ns

    # Quiet hours would hold the push back, so the result must not depend on the time of day.
    monkeypatch.setattr(ns, "quiet_until", lambda now, s: None)
    user = User(
        name="Push User",
        email="push@fieldservice.com",
        mobile="9990001111",
        password_hash=hash_password("Pass1234!"),
        role=UserRole.FIELD_SALES_EXECUTIVE,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    svc = NotificationService(db_session)
    await svc.register_device(user=user, token="tok-valid", platform="android")
    await svc.register_device(user=user, token="tok-stale", platform="ios")
    n = await svc.notify(
        user_id=user.id,
        category="alerts",
        rule_key="alert",
        title="Alert",
        body="Check visits",
        dedupe_key="test:fcm:cleanup",
        route="/alerts",
    )
    assert n is not None
    await db_session.commit()

    class FakeSender:
        async def send(
            self, tokens: list[str], title: str, body: str, data: dict[str, str]
        ) -> PushResult:
            return PushResult(ok=True, invalid_tokens=["tok-stale"])

    sent = await svc.dispatch(sender=FakeSender())
    assert sent == 1

    remaining = (
        (await db_session.execute(select(DeviceToken.token).where(DeviceToken.user_id == user.id)))
        .scalars()
        .all()
    )
    assert remaining == ["tok-valid"]

    refreshed = await db_session.get(Notification, n.id)
    assert refreshed is not None
    assert refreshed.push_state == "sent"
