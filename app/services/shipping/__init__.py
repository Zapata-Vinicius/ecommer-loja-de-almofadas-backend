from fastapi import Depends

from app.core.config import Settings, settings
from app.services.shipping.base import (
    LabelResult,
    ShippingError,
    ShippingItemDimensions,
    ShippingOption,
    ShippingProvider,
    ShippingRateLimitError,
    aggregate_items,
)
from app.services.shipping.melhorenvio import (
    MelhorEnvioShippingProvider,
    clear_quote_cache,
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
    if cfg.shipping_provider == "melhorenvio":
        token = (
            cfg.melhor_envio_token.get_secret_value().strip()
            if cfg.melhor_envio_token is not None
            else ""
        )
        if not token or not cfg.melhor_envio_origin_cep or not cfg.melhor_envio_user_agent:
            raise ShippingError("Melhor Envio shipping provider is not properly configured")
        return MelhorEnvioShippingProvider(
            env=cfg.melhor_envio_env,
            token=token,
            origin_cep=cfg.melhor_envio_origin_cep,
            user_agent=cfg.melhor_envio_user_agent,
            allowed_services=cfg.melhor_envio_allowed_services,
        )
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
    "MelhorEnvioShippingProvider",
    "MockShippingProvider",
    "ShippingError",
    "ShippingItemDimensions",
    "ShippingOption",
    "ShippingProvider",
    "ShippingRateLimitError",
    "aggregate_items",
    "clear_quote_cache",
    "get_shipping_provider",
    "get_shipping_provider_dep",
]
