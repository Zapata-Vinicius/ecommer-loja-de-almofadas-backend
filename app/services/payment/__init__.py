from app.core.config import Settings, settings
from app.services.payment.base import (
    CheckoutResponse,
    PaymentError,
    PaymentEvent,
    PaymentProvider,
    WebhookPayloadError,
    WebhookSignatureError,
)
from app.services.payment.mock import (
    MOCK_SIGNATURE_HEADER,
    MockPaymentProvider,
    compute_mock_signature,
)


def get_payment_provider(
    provider_name: str | None = None,
    *,
    app_settings: Settings | None = None,
) -> PaymentProvider:
    cfg = app_settings or settings
    resolved = (provider_name or cfg.payment_provider).strip().lower()
    if resolved == "mock":
        return MockPaymentProvider(cfg.payment_webhook_secret.get_secret_value())
    raise PaymentError(f"Unsupported payment provider: {resolved!r}")


def get_payment_provider_dep() -> PaymentProvider:
    """Dependência FastAPI sem parâmetros (evita expor Settings no OpenAPI)."""
    return get_payment_provider()


__all__ = [
    "CheckoutResponse",
    "MOCK_SIGNATURE_HEADER",
    "MockPaymentProvider",
    "PaymentError",
    "PaymentEvent",
    "PaymentProvider",
    "WebhookPayloadError",
    "WebhookSignatureError",
    "compute_mock_signature",
    "get_payment_provider",
    "get_payment_provider_dep",
]
