from app.core.config import Settings, settings
from app.services.shipping.base import (
    LabelResult,
    ShippingError,
    ShippingItemDimensions,
    ShippingOption,
    ShippingProvider,
)
from app.services.shipping.mock import (
    MOCK_PAC_OPTION,
    MOCK_SEDEX_OPTION,
    MockShippingProvider,
)


def get_shipping_provider(app_settings: Settings | None = None) -> ShippingProvider:
    cfg = app_settings or settings
    if cfg.shipping_provider == "mock":
        return MockShippingProvider()
    raise ShippingError(f"Unsupported SHIPPING_PROVIDER: {cfg.shipping_provider!r}")


def get_shipping_provider_dep() -> ShippingProvider:
    """Dependência FastAPI sem parâmetros (evita expor Settings no OpenAPI)."""
    return get_shipping_provider()


__all__ = [
    "LabelResult",
    "MOCK_PAC_OPTION",
    "MOCK_SEDEX_OPTION",
    "MockShippingProvider",
    "ShippingError",
    "ShippingItemDimensions",
    "ShippingOption",
    "ShippingProvider",
    "get_shipping_provider",
    "get_shipping_provider_dep",
]
