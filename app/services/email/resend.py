from collections.abc import Callable
import logging

import httpx

from app.services.email.base import (
    EmailMessage,
    EmailProviderError,
    EmailSendResult,
    sanitize_error_message,
)

logger = logging.getLogger(__name__)

RESEND_EMAILS_URL = "https://api.resend.com/emails"
RESEND_TIMEOUT_SECONDS = 8.0


class ResendEmailProvider:
    """Provedor HTTP de e-mail via API do Resend."""

    provider_name = "resend"

    def __init__(
        self,
        *,
        api_key: str,
        email_from: str,
        timeout: float = RESEND_TIMEOUT_SECONDS,
        client_factory: Callable[[], httpx.Client] | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._email_from = email_from.strip()
        self._timeout = timeout
        self._client_factory = client_factory

    def _build_client(self) -> httpx.Client:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.Client(timeout=self._timeout)

    def send(self, message: EmailMessage) -> EmailSendResult:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Idempotency-Key": message.idempotency_key,
            "Content-Type": "application/json",
        }
        payload = {
            "from": message.sender or self._email_from,
            "to": [message.to],
            "subject": message.subject,
            "html": message.html,
            "text": message.text,
        }

        try:
            with self._build_client() as client:
                response = client.post(
                    RESEND_EMAILS_URL,
                    headers=headers,
                    json=payload,
                    timeout=self._timeout,
                )
        except httpx.TimeoutException as exc:
            logger.warning(
                "Resend request timed out template=%s idempotency_key=%s",
                message.template_name,
                message.idempotency_key,
            )
            raise EmailProviderError("Resend request timed out") from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "Resend HTTP transport error template=%s idempotency_key=%s error_type=%s",
                message.template_name,
                message.idempotency_key,
                type(exc).__name__,
            )
            raise EmailProviderError(
                sanitize_error_message(f"Resend transport error: {type(exc).__name__}")
            ) from exc

        if response.status_code < 200 or response.status_code >= 300:
            logger.warning(
                "Resend rejected email template=%s idempotency_key=%s status=%s",
                message.template_name,
                message.idempotency_key,
                response.status_code,
            )
            raise EmailProviderError(
                f"Resend HTTP {response.status_code}",
                uncertain=not (400 <= response.status_code < 500)
                or response.status_code in {408, 409},
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise EmailProviderError("Resend returned invalid JSON response") from exc

        provider_message_id = body.get("id") if isinstance(body, dict) else None
        if not isinstance(provider_message_id, str) or not provider_message_id.strip():
            raise EmailProviderError("Resend response missing message id")

        logger.info(
            "Resend email accepted template=%s idempotency_key=%s",
            message.template_name,
            message.idempotency_key,
        )
        return EmailSendResult(
            provider=self.provider_name,
            provider_message_id=provider_message_id.strip(),
        )
