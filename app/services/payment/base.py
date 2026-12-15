"""Interface do provedor de pagamento (Payment Adapter)."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from app.models.order import PaymentStatus

if TYPE_CHECKING:
    from app.models.order import Order


class PaymentError(Exception):
    """Erro genérico ao interagir com provedor de pagamento."""


class WebhookSignatureError(PaymentError):
    """Assinatura do webhook ausente ou inválida."""


class WebhookPayloadError(PaymentError):
    """Payload do webhook malformado ou com campos inválidos."""


@dataclass(frozen=True)
class CheckoutResponse:
    provider: str
    external_payment_id: str
    checkout_url: str | None
    pix_qr_code: str | None


@dataclass(frozen=True)
class PaymentEvent:
    provider: str
    external_payment_id: str
    status: PaymentStatus
    event_id: str | None
    paid_at: datetime | None
    raw_status: str


class PaymentProvider(Protocol):
    provider_name: str

    def create_checkout(self, order: "Order") -> CheckoutResponse: ...

    def verify_and_parse_webhook(
        self, raw_body: bytes, headers: Mapping[str, str]
    ) -> PaymentEvent: ...
