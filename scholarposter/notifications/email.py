"""Email notification backend via SMTP."""
from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage

from loguru import logger

from scholarposter.notifications.base import BaseNotifier


def send_mail(
    msg: EmailMessage, host: str, port: int,
    user: str | None = None, password: str | None = None,
) -> None:
    """Send msg over verified TLS: implicit on 465, mandatory STARTTLS elsewhere.

    Raises before login or send when the server offers no TLS (fail closed).
    """
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=10, context=ctx) as server:
            _login_and_send(server, msg, user, password)
        return
    with smtplib.SMTP(host, port, timeout=10) as server:
        server.ehlo()
        if not server.has_extn("starttls"):
            raise smtplib.SMTPNotSupportedError(f"{host}:{port} does not offer STARTTLS")
        server.starttls(context=ctx)
        server.ehlo()  # re-ehlo after STARTTLS per SMTP spec
        _login_and_send(server, msg, user, password)


def _login_and_send(server, msg: EmailMessage, user: str | None, password: str | None) -> None:
    if user and password:
        server.login(user, password)
    server.send_message(msg)


class EmailNotifier(BaseNotifier):
    def __init__(self, smtp_host: str, smtp_port: int, from_addr: str, to_addr: str):
        self._smtp_host = smtp_host
        self._smtp_port = smtp_port
        self._from_addr = from_addr
        self._to_addr = to_addr

    def notify(self, platform: str, toot_id: str, error: str) -> None:
        msg = EmailMessage()
        msg["Subject"] = f"scholarposter failure: {platform}"
        msg["From"] = self._from_addr
        msg["To"] = self._to_addr
        msg.set_content(self.format_message(platform, toot_id, error))
        try:
            send_mail(
                msg, self._smtp_host, self._smtp_port,
                os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASSWORD"),
            )
        except Exception as e:
            logger.warning(f"Email notification failed: {e}")
