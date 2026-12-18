from app.core.config import Settings, settings
from app.services.payment.base import (
    CheckoutResponse,
    PaymentError,
    PaymentEvent,
    PaymentProvider,
    WebhookPayloadError,
    WebhookSignatureError,
)
from app.services.payment.mercadopago import (
    MercadoPagoPaymentDetails,
    MercadoPagoPaymentProvider,
    MercadoPagoPreferenceResult,
    compute_mercadopago_signature,
    verify_mercadopago_signature,
)
from app.services.payment.mock import (
    MOCK_SIGNATURE_HEADER,
    MockPaymentProvider,
    compute_mock_signature,
)


def get_mercadopago_provider(
    *,
    app_settings: Settings | None = None,
) -> MercadoPagoPaymentProvider:
    cfg = app_settings or settings
    token = (
        cfg.mercadopago_access_token.get_secret_value()
        if cfg.mercadopago_access_token is not None
        else ""
    )
    return MercadoPagoPaymentProvider(
        access_token=token,
        mp_env=cfg.mercadopago_env,
        webhook_secret=cfg.payment_webhook_secret.get_secret_value(),
        frontend_url=cfg.frontend_url,
        backend_public_url=cfg.backend_public_url,
    )


def get_mercadopago_provider_dep() -> MercadoPagoPaymentProvider:
    """Dependência FastAPI sem parâmetros (evita expor Settings no OpenAPI)."""
    return get_mercadopago_provider()


def get_payment_provider(
    provider_name: str | None = None,
    *,
    app_settings: Settings | None = None,
) -> PaymentProvider:
    cfg = app_settings or settings
    resolved = (provider_name or cfg.payment_provider).strip().lower()
    if resolved == "mock":
        return MockPaymentProvider(cfg.payment_webhook_secret.get_secret_value())
    if resolved == "mercadopago":
        return get_mercadopago_provider(app_settings=cfg)
    raise PaymentError(f"Unsupported payment provider: {resolved!r}")


def get_payment_provider_dep() -> PaymentProvider:
    """Dependência FastAPI sem parâmetros (evita expor Settings no OpenAPI)."""
    return get_payment_provider()


__all__ = [
    "CheckoutResponse",
    "MOCK_SIGNATURE_HEADER",
    "MercadoPagoPaymentDetails",
    "MercadoPagoPaymentProvider",
    "MercadoPagoPreferenceResult",
    "MockPaymentProvider",
    "PaymentError",
    "PaymentEvent",
    "PaymentProvider",
    "WebhookPayloadError",
    "WebhookSignatureError",
    "compute_mercadopago_signature",
    "compute_mock_signature",
    "get_mercadopago_provider",
    "get_mercadopago_provider_dep",
    "get_payment_provider",
    "get_payment_provider_dep",
    "verify_mercadopago_signature",
]
