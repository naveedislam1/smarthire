"""Pluggable notification sender.

A tiny interface so a real transport (SMTP, SMS, push) can be swapped in later.
The default :class:`LogSender` just logs — it simulates delivery without any
external dependency.
"""

from smarthire_common.logging import get_logger

from app.models import Notification

logger = get_logger(__name__)


class LogSender:
    """Sender that "delivers" a notification by logging it."""

    async def send(self, notification: Notification) -> None:
        logger.info(
            "Notification to candidate %s [%s]: %s",
            notification.candidate_id,
            notification.type,
            notification.message,
        )
