from dataclasses import dataclass
import re
from typing import Protocol

from app.core.config import settings


MAX_ERROR_MESSAGE_LENGTH = 500
_BEARER_RE = re.compile(r"(?i)bearer\s+\S+")
_RESEND_KEY_RE = re.compile(r"\bre_[A-Za-z0-9_-]{8,}")
_TOKEN_QUERY_RE = re.compile(r"(?i)(token=)[^&\s\"'<>]+")


class EmailProviderError(Exception):
    def __init__(self, message: str, *, uncertain: bool = True) -> None:
        super().__init__(message)
        self.uncertain = uncertain


def sanitize_error_message(raw: str | None, *, max_length: int = MAX_ERROR_MESSAGE_LENGTH) -> str:
    if not raw:
        return "Email provider error"
    key = settings.resend_api_key
    if key and (secret := key.get_secret_value().strip()):
        raw = raw.replace(secret, "[REDACTED]")
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", raw)
    cleaned = _RESEND_KEY_RE.sub("[REDACTED]", cleaned)
    cleaned = _TOKEN_QUERY_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = re.sub(r"[\r\n\t]+", " ", cleaned)
    cleaned = "".join(ch if ch.isprintable() else " " for ch in cleaned).strip()
    if not cleaned:
        return "Email provider error"
    if len(cleaned) > max_length:
        return cleaned[: max_length - 3].rstrip() + "..."
    return cleaned


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    html: str
    text: str
    idempotency_key: str
    template_name: str
    action_url: str | None = None
    sender: str | None = None


@dataclass(frozen=True)
class EmailSendResult:
    provider: str
    provider_message_id: str | None


class EmailProvider(Protocol):
    provider_name: str

    def send(self, message: EmailMessage) -> EmailSendResult: ...
