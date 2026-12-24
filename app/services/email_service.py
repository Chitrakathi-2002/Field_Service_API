"""Outbound email via the configured SMTP server.

When SMTP is not configured the message is *not* sent and only the subject is logged (never the
recipient or the body, which may contain secrets such as reset links).

Delivery errors propagate (``smtplib.SMTPException`` / ``OSError``) so that the background job
calling this can retry with backoff; emails are never sent from inside an HTTP request.
"""

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.core.config import settings

logger = logging.getLogger(__name__)


class EmailService:
    @property
    def configured(self) -> bool:
        return bool(settings.smtp_host and settings.smtp_from_email)

    async def send(self, *, to: str, subject: str, text: str) -> bool:
        if not self.configured:
            logger.warning("SMTP not configured; email not sent", extra={"subject": subject})
            return False
        message = EmailMessage()
        message["From"] = settings.smtp_from_email
        message["To"] = to
        message["Subject"] = subject
        message.set_content(text)
        await asyncio.to_thread(self._send_sync, message)
        logger.info("Email sent", extra={"subject": subject})
        return True

    def _send_sync(self, message: EmailMessage) -> None:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
            if settings.smtp_starttls:
                smtp.starttls(context=ssl.create_default_context())
            if settings.smtp_username and settings.smtp_password:
                smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
            smtp.send_message(message)
