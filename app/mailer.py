"""Email, only when EMAIL_BACKEND=smtp: a code to prove the address, then the link."""

from __future__ import annotations

import logging
import smtplib
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formataddr

from app.config import Settings
from app.db import Database, iso, now_utc, sha

logger = logging.getLogger(__name__)


def deliver(settings: Settings, to: str, subject: str, body: str) -> bool:
    msg = EmailMessage()
    msg["Subject"], msg["To"] = subject, to
    msg["From"] = formataddr((settings.email_from_name, settings.email_from_address))
    msg.set_content(body)
    try:
        cls = smtplib.SMTP_SSL if settings.smtp_port == 465 else smtplib.SMTP
        with cls(settings.smtp_host, settings.smtp_port, timeout=15) as server:
            if settings.smtp_port != 465:
                server.starttls()
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
        return True
    except (OSError, smtplib.SMTPException) as exc:
        logger.warning("Email could not be sent (%s)", type(exc).__name__)
        return False


class Mailer:
    """Limits stop the bot being used to flood a stranger's inbox."""

    def __init__(self, settings: Settings, db: Database, transport=deliver) -> None:
        self.settings, self.db, self.transport = settings, db, transport

    def _count(self, where: str, *params) -> int:
        return self.db.one(f"SELECT count(*) n FROM email_log WHERE {where}", *params)["n"]

    def send(self, user_id: str, to: str, kind: str, subject: str, body: str) -> bool:
        day, hour = iso(now_utc() - timedelta(days=1)), iso(now_utc() - timedelta(hours=1))
        address = sha(to)
        if self._count("created_at >= ?", day) >= self.settings.daily_email_cap:
            logger.warning("Daily email cap reached")
            return False
        if kind == "code" and (self._count("kind = 'code' AND user_id = ? AND created_at >= ?", user_id, day) >= 3
                               or self._count("kind = 'code' AND address_hash = ? AND created_at >= ?", address, hour)):
            logger.info("Verification code limit reached")
            return False
        self.db.run("INSERT INTO email_log (user_id, address_hash, kind, created_at) VALUES (?, ?, ?, ?)",
                    user_id, address, kind, iso())
        return self.transport(self.settings, to, subject, body)
