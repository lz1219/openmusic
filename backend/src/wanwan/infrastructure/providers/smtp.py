import smtplib
import ssl
from contextlib import suppress
from dataclasses import dataclass, field
from email.message import EmailMessage
from threading import BoundedSemaphore
from typing import Literal


class MailDeliveryError(RuntimeError):
    pass


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    sender: str
    mode: Literal["ssl", "starttls"]
    username: str = ""
    password: str = field(default="", repr=False)
    timeout_seconds: float = 5
    max_concurrent: int = 2

    def __post_init__(self) -> None:
        if not self.host or not 1 <= self.port <= 65535 or not self.sender:
            raise ValueError("SMTP host, port and sender are required")
        if self.mode not in ("ssl", "starttls") or bool(self.username) != bool(
            self.password
        ):
            raise ValueError("Invalid SMTP TLS or login configuration")
        if not 0 < self.timeout_seconds <= 30 or not 1 <= self.max_concurrent <= 8:
            raise ValueError("Invalid SMTP timeout or concurrency limit")


class SmtpSender:
    def __init__(self, settings: SmtpSettings) -> None:
        self._settings = settings
        self._context = ssl.create_default_context()
        self._slots = BoundedSemaphore(settings.max_concurrent)

    def send_text(self, recipient: str, subject: str, text: str) -> None:
        if not self._slots.acquire(blocking=False):
            raise MailDeliveryError("SMTP delivery capacity reached")
        try:
            self._deliver(recipient, subject, text)
        except (smtplib.SMTPException, OSError, ValueError):
            raise MailDeliveryError("SMTP delivery failed") from None
        finally:
            self._slots.release()

    def _deliver(self, recipient: str, subject: str, text: str) -> None:
        settings = self._settings
        message = EmailMessage()
        message["From"] = settings.sender
        message["To"] = recipient
        message["Subject"] = subject
        message.set_content(text)

        if settings.mode == "ssl":
            client = smtplib.SMTP_SSL(
                settings.host,
                settings.port,
                timeout=settings.timeout_seconds,
                context=self._context,
            )
        else:
            client = smtplib.SMTP(
                settings.host, settings.port, timeout=settings.timeout_seconds
            )
        try:
            if settings.mode == "starttls":
                client.starttls(context=self._context)
            if settings.username:
                client.login(settings.username, settings.password)
            client.send_message(message)
            with suppress(smtplib.SMTPException, OSError):
                client.quit()
        finally:
            with suppress(OSError):
                client.close()
