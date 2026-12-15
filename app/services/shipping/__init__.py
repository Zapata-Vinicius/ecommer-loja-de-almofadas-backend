from fastapi import Depends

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
from app.services.storage_service import (
    StorageAdapter,
    get_storage_adapter,
    get_storage_adapter_dep,
)


def get_shipping_provider(
    app_settings: Settings | None = None,
    *,
    storage: StorageAdapter | None = None,
) -> ShippingProvider:
    cfg = app_settings or settings
    if cfg.shipping_provider == "mock":
        return MockShippingProvider(storage=storage or get_storage_adapter(cfg))
    raise ShippingError(f"Unsupported SHIPPING_PROVIDER: {cfg.shipping_provider!r}")


def get_shipping_provider_dep(
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> ShippingProvider:
    """Dependência FastAPI sem expor Settings no OpenAPI."""
    return get_shipping_provider(storage=storage)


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
