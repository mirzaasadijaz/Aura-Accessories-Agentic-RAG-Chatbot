"""Consent-based human hand-off.

Nothing is sent unless the customer submits the form with explicit consent.
In ``demo`` mode (the default) no email is sent at all: the API returns the
message that *would* be sent so the flow can be demonstrated safely.
"""

from __future__ import annotations

import logging
import re
import secrets
import smtplib
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage

from pydantic import BaseModel, Field, field_validator

from aura.config import Settings

logger = logging.getLogger("aura.handoff")

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")


class HandoffRequest(BaseModel):
    session_id: str = Field(..., min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    email: str = Field(..., max_length=254)
    name: str = Field("", max_length=80)
    message: str = Field(..., min_length=5, max_length=1000)
    include_transcript: bool = False
    consent: bool
    website: str = Field("", max_length=200)  # honeypot: real users never fill this hidden field

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        value = value.strip()
        if not _EMAIL_RE.match(value) or ".." in value:
            raise ValueError("Please enter a valid email address.")
        return value

    @field_validator("name", "message")
    @classmethod
    def _strip(cls, value: str) -> str:
        return re.sub(r"[\r\n\t]+", " ", value).strip() if value else value

    @field_validator("consent")
    @classmethod
    def _must_consent(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("Consent is required before contacting the team.")
        return value


@dataclass
class HandoffOutcome:
    ticket_id: str
    delivered: bool
    mode: str
    preview: str | None = None


def format_transcript(turns: list[dict]) -> str:
    lines = []
    for turn in turns:
        speaker = "Customer" if turn.get("role") == "customer" else "Assistant"
        lines.append(f"{speaker}: {turn.get('text', '')}")
    return "\n".join(lines)


def compose_email(settings: Settings, req: HandoffRequest, transcript: list[dict], ticket_id: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = f"[{settings.store_name}] Support request {ticket_id}"
    msg["From"] = settings.smtp_from or settings.support_email or "aura-assistant@localhost"
    msg["To"] = settings.support_email or "support@example.invalid"
    msg["Reply-To"] = req.email
    body = [
        f"Support request {ticket_id}",
        f"Received: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        f"Name: {req.name or '(not provided)'}",
        f"Email: {req.email}",
        "",
        "Message:",
        req.message,
    ]
    if req.include_transcript and transcript:
        body += ["", "Conversation summary (reviewed and shared by the customer):", format_transcript(transcript)]
    else:
        body += ["", "The customer chose not to share the conversation."]
    msg.set_content("\n".join(body))
    return msg


class HandoffService:
    def __init__(self, settings: Settings):
        self.settings = settings

    @property
    def enabled(self) -> bool:
        if self.settings.handoff_mode == "demo":
            return True
        if self.settings.handoff_mode == "smtp":
            return bool(self.settings.smtp_host and self.settings.support_email)
        return False

    def submit(self, req: HandoffRequest, transcript: list[dict]) -> HandoffOutcome:
        ticket_id = "AURA-" + secrets.token_hex(3).upper()
        email = compose_email(self.settings, req, transcript, ticket_id)
        if self.settings.handoff_mode == "demo":
            logger.info("handoff_demo ticket=%s transcript_shared=%s", ticket_id, req.include_transcript)
            return HandoffOutcome(ticket_id, delivered=False, mode="demo", preview=email.get_content())
        if self.settings.handoff_mode != "smtp" or not self.enabled:
            raise RuntimeError("Hand-off is not configured")
        self._send(email)
        logger.info("handoff_sent ticket=%s transcript_shared=%s", ticket_id, req.include_transcript)
        return HandoffOutcome(ticket_id, delivered=True, mode="smtp")

    def _send(self, email: EmailMessage) -> None:
        s = self.settings
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15) as smtp:
            if s.smtp_starttls:
                smtp.starttls()
            if s.smtp_username:
                smtp.login(s.smtp_username, s.smtp_password)
            smtp.send_message(email)
