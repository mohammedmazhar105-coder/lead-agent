"""Pluggable email providers.

Selection is explicit and dry-run by default:

* ``FakeEmailProvider`` performs **no** network I/O and is the default. It
  records what would have been sent, so the whole pipeline is testable without
  ever contacting a mail server.
* ``SmtpEmailProvider`` performs a real SMTP send. It is only constructed when
  the provider is configured as ``smtp``; the service still refuses to use it
  unless sending has been explicitly enabled.

Neither provider is ever constructed with secrets read from anywhere other than
:class:`app.config.settings.Settings`.
"""

from __future__ import annotations

import smtplib
import ssl
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from app.config.settings import Settings
from app.outreach.models import SendStatus


@dataclass(frozen=True)
class OutgoingMessage:
    sender_email: str
    to_email: str
    subject: str
    body: str
    sender_name: str = ""
    reply_to: str = ""
    headers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class SendResult:
    status: SendStatus
    message_id: str = ""
    error: str = ""
    # True when the failure looks transient (connection reset, timeout, server
    # disconnect) and a bounded retry is worthwhile. Permanent failures
    # (authentication, refused recipient) stay False.
    retryable: bool = False


class EmailProvider(ABC):
    """A transport that turns an :class:`OutgoingMessage` into a send result."""

    name: str = "provider"

    @abstractmethod
    def send(self, message: OutgoingMessage) -> SendResult:
        """Attempt to deliver ``message``; never raise on a normal failure."""


@dataclass
class FakeEmailProvider(EmailProvider):
    """Records messages in memory. Never touches the network."""

    name: str = "fake"
    sent: list[OutgoingMessage] = field(default_factory=list)

    def send(self, message: OutgoingMessage) -> SendResult:
        self.sent.append(message)
        return SendResult(status=SendStatus.SENT, message_id=f"fake-{len(self.sent)}")


class SmtpEmailProvider(EmailProvider):
    """A real SMTP transport (STARTTLS by default)."""

    name = "smtp"

    def __init__(
        self,
        *,
        host: str,
        port: int = 587,
        username: str = "",
        password: str = "",
        use_tls: bool = True,
    ) -> None:
        if not host.strip():
            raise ValueError("SMTP host is required (LEAD_AGENT_OUTREACH_SMTP_HOST)")
        self.host = host
        self.port = int(port)
        self.username = username
        self.password = password
        self.use_tls = use_tls

    def send(self, message: OutgoingMessage) -> SendResult:
        email = EmailMessage()
        sender = (
            formataddr((message.sender_name, message.sender_email))
            if message.sender_name
            else message.sender_email
        )
        email["From"] = sender
        email["To"] = message.to_email
        email["Subject"] = message.subject
        if message.reply_to:
            email["Reply-To"] = message.reply_to
        for key, value in message.headers:
            email[key] = value
        message_id = make_msgid()
        email["Message-ID"] = message_id
        email.set_content(message.body)
        try:
            with smtplib.SMTP(self.host, self.port, timeout=30) as server:
                if self.use_tls:
                    # Verify the server certificate and hostname. The stdlib
                    # default (ssl._create_stdlib_context, used when no context
                    # is passed) disables both checks, so pass a verifying
                    # context explicitly.
                    server.starttls(context=ssl.create_default_context())
                if self.username:
                    server.login(self.username, self.password)
                server.send_message(email)
        except (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused) as exc:
            # Permanent: retrying cannot help, and is treated as a real failure.
            return SendResult(
                status=SendStatus.FAILED,
                error=f"{type(exc).__name__}: {exc}",
                retryable=False,
            )
        except (OSError, smtplib.SMTPException) as exc:
            # Never include the message body or credentials in the error.
            return SendResult(
                status=SendStatus.FAILED,
                error=f"{type(exc).__name__}: {exc}",
                retryable=True,
            )
        return SendResult(status=SendStatus.SENT, message_id=message_id)


def build_provider(settings: Settings) -> EmailProvider:
    """Choose the configured provider. Defaults to the safe fake provider."""
    kind = settings.outreach_provider.strip().lower()
    if kind == "smtp":
        return SmtpEmailProvider(
            host=settings.outreach_smtp_host,
            port=settings.outreach_smtp_port,
            username=settings.outreach_smtp_username,
            password=settings.outreach_smtp_password,
            use_tls=settings.outreach_smtp_use_tls,
        )
    return FakeEmailProvider()


__all__ = [
    "EmailProvider",
    "FakeEmailProvider",
    "OutgoingMessage",
    "SendResult",
    "SmtpEmailProvider",
    "build_provider",
]
