"""Notification senders.

* :class:`SmtpSender` delivers email over SMTP. Locally docker-compose runs
  Mailpit (UI at http://localhost:8025), which accepts every message and shows it.
* :class:`LogSender` only logs — the default outside docker (tests, plain runs).

``send`` raises on failure; the consumer retries and, if it keeps failing,
dead-letters the event. Because the notification row records whether the email
went out, a retried event resends only an email that was never sent.
"""

from __future__ import annotations

import asyncio
import smtplib
from email.message import EmailMessage
from typing import Protocol

from smarthire_common.logging import get_logger

logger = get_logger(__name__)


class Sender(Protocol):
    sends_email: bool

    async def send(self, *, to: str | None, subject: str, body: str) -> None: ...


class LogSender:
    """Sender that "delivers" a notification by logging it."""

    sends_email = False

    async def send(self, *, to: str | None, subject: str, body: str) -> None:
        logger.info("Notification to %s — %s: %s", to or "(no email)", subject, body)


class SmtpSender:
    sends_email = True

    def __init__(
        self,
        *,
        host: str,
        port: int,
        sender: str,
        username: str | None = None,
        password: str | None = None,
        starttls: bool = False,
        timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        self.sender = sender
        self.username = username
        self.password = password
        self.starttls = starttls
        self.timeout = timeout

    def _send_sync(self, message: EmailMessage) -> None:
        with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as smtp:
            if self.starttls:
                smtp.starttls()
            if self.username and self.password:
                smtp.login(self.username, self.password)
            smtp.send_message(message)

    async def send(self, *, to: str | None, subject: str, body: str) -> None:
        if not to:
            raise ValueError("No recipient address")
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
        await asyncio.to_thread(self._send_sync, message)
        logger.info("Emailed %s: %s", to, subject)


def build_sender(settings) -> Sender:
    if settings.notification_channel == "smtp":
        return SmtpSender(
            host=settings.smtp_host,
            port=settings.smtp_port,
            sender=settings.smtp_from,
            username=settings.smtp_username,
            password=settings.smtp_password,
            starttls=settings.smtp_starttls,
        )
    return LogSender()
