"""Implementação Mock do provedor de pagamento (Etapa 4A)."""

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import hmac
import json
from typing import TYPE_CHECKING

from app.models.order import PaymentStatus
from app.services.payment.base import (
    CheckoutResponse,
    PaymentEvent,
    WebhookPayloadError,
    WebhookSignatureError,
)

if TYPE_CHECKING:
    from app.models.order import Order

MOCK_SIGNATURE_HEADER = "x-mock-signature"
ALLOWED_WEBHOOK_STATUSES = frozenset(
    {PaymentStatus.PAID, PaymentStatus.FAILED, PaymentStatus.REFUNDED}
)


def compute_mock_signature(raw_body: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


class MockPaymentProvider:
    """Provedor fictício com checkout determinístico e webhook assinado por HMAC-SHA256."""

    provider_name: str = "mock"

    def __init__(self, webhook_secret: str) -> None:
        self._webhook_secret = webhook_secret

    def create_checkout(self, order: "Order") -> CheckoutResponse:
        external_payment_id = f"mock_pay_{order.id.hex}"
        return CheckoutResponse(
            provider=self.provider_name,
            external_payment_id=external_payment_id,
            checkout_url=f"https://mock-payments.local/checkout/{external_payment_id}",
            pix_qr_code=f"000201MOCK{order.id.hex[:16].upper()}{order.total_cents:08d}",
        )

    def verify_and_parse_webhook(
        self, raw_body: bytes, headers: Mapping[str, str]
    ) -> PaymentEvent:
        signature: str | None = None
        for key, value in headers.items():
            if key.lower() == MOCK_SIGNATURE_HEADER:
                signature = value.strip().lower()
                break

        if not signature:
            raise WebhookSignatureError("Missing X-Mock-Signature header")

        expected = compute_mock_signature(raw_body, self._webhook_secret)
        if not hmac.compare_digest(expected, signature):
            raise WebhookSignatureError("Invalid X-Mock-Signature header")

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WebhookPayloadError("Invalid JSON webhook payload") from exc

        if not isinstance(data, dict):
            raise WebhookPayloadError("Webhook payload must be a JSON object")

        external_payment_id = data.get("external_payment_id")
        if not isinstance(external_payment_id, str) or not external_payment_id.strip():
            raise WebhookPayloadError("external_payment_id must be a non-empty string")

        raw_status = data.get("status")
        if not isinstance(raw_status, str):
            raise WebhookPayloadError("status must be a string")
        try:
            parsed_status = PaymentStatus(raw_status)
        except ValueError as exc:
            raise WebhookPayloadError(f"Unsupported payment status: {raw_status!r}") from exc

        if parsed_status not in ALLOWED_WEBHOOK_STATUSES:
            raise WebhookPayloadError(
                f"Webhook status must be one of PAID, FAILED, REFUNDED; got {raw_status!r}"
            )

        event_id = data.get("event_id")
        if event_id is not None and not isinstance(event_id, str):
            raise WebhookPayloadError("event_id must be a string when provided")

        paid_at: datetime | None = None
        raw_paid_at = data.get("paid_at")
        if raw_paid_at is not None:
            if not isinstance(raw_paid_at, str):
                raise WebhookPayloadError("paid_at must be an ISO-8601 string")
            try:
                parsed_dt = datetime.fromisoformat(raw_paid_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise WebhookPayloadError("Invalid paid_at ISO-8601 timestamp") from exc
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
            paid_at = parsed_dt

        return PaymentEvent(
            provider=self.provider_name,
            external_payment_id=external_payment_id.strip(),
            status=parsed_status,
            event_id=event_id,
            paid_at=paid_at,
            raw_status=raw_status,
        )
