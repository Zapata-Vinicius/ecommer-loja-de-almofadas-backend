from fastapi import Depends

from app.core.config import Settings, settings
from app.services.invoice.base import InvoiceError, InvoiceProvider, NfeResult
from app.services.invoice.bling import BlingInvoiceProvider
from app.services.invoice.mock import MockInvoiceProvider, generate_mock_nfe_key
from app.services.storage_service import (
    StorageAdapter,
    get_storage_adapter,
    get_storage_adapter_dep,
)


def get_invoice_provider(
    app_settings: Settings | None = None,
    *,
    storage: StorageAdapter | None = None,
) -> InvoiceProvider:
    cfg = app_settings or settings
    resolved_storage = storage or get_storage_adapter(cfg)
    if cfg.invoice_provider == "mock":
        return MockInvoiceProvider(resolved_storage)
    if cfg.invoice_provider == "bling":
        return BlingInvoiceProvider()
    raise InvoiceError(f"Unsupported INVOICE_PROVIDER: {cfg.invoice_provider!r}")


def get_invoice_provider_dep(
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> InvoiceProvider:
    """Dependência FastAPI sem expor Settings no OpenAPI."""
    return get_invoice_provider(storage=storage)


__all__ = [
    "BlingInvoiceProvider",
    "InvoiceError",
    "InvoiceProvider",
    "MockInvoiceProvider",
    "NfeResult",
    "generate_mock_nfe_key",
    "get_invoice_provider",
    "get_invoice_provider_dep",
]
