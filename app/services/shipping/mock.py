"""Implementação Mock do provedor de frete (Etapas 4A e 5A)."""

from typing import TYPE_CHECKING

from app.services.pdf_utils import build_simple_pdf
from app.services.shipping.base import (
    LabelResult,
    ShippingItemDimensions,
    ShippingOption,
)
from app.services.storage_service import StorageAdapter, get_storage_adapter

if TYPE_CHECKING:
    from app.models.order import Order

MOCK_PAC_OPTION = ShippingOption(
    service_code="mock_pac",
    service_id="mock_pac",
    service_name="PAC (Mock)",
    carrier="Correios (Mock)",
    price_cents=1990,
    estimated_days=7,
    provider="mock",
)

MOCK_SEDEX_OPTION = ShippingOption(
    service_code="mock_sedex",
    service_id="mock_sedex",
    service_name="SEDEX (Mock)",
    carrier="Correios (Mock)",
    price_cents=3490,
    estimated_days=2,
    provider="mock",
)


class MockShippingProvider:
    """Provedor fictício determinístico para desenvolvimento e testes."""

    def __init__(self, storage: StorageAdapter | None = None) -> None:
        self._storage = storage

    def quote_shipping(
        self,
        items_with_dimensions: list[ShippingItemDimensions],
        dest_zip_code: str,
    ) -> list[ShippingOption]:
        if not items_with_dimensions:
            return []
        return [MOCK_PAC_OPTION, MOCK_SEDEX_OPTION]

    def create_label(self, order: "Order", nfe_key: str) -> LabelResult:
        storage = self._storage or get_storage_adapter()
        tracking = f"MOCK{order.id.hex[:10].upper()}"

        address = getattr(order, "shipping_address_snapshot", None) or {}
        zip_code = address.get("zip_code", "N/A")
        city = address.get("city", "N/A")
        state = address.get("state", "N/A")
        service_name = getattr(order, "shipping_service_name", None) or "Frete Mock"

        lines = [
            f"Pedido: {order.id}",
            f"Codigo de Rastreio: {tracking}",
            f"Servico: {service_name}",
            f"Chave NF-e: {nfe_key}",
            f"Destino: {city}/{state} - CEP {zip_code}",
            "Etiqueta simulada (MockShippingProvider - sem validade postal).",
        ]
        pdf_bytes = build_simple_pdf("ETIQUETA DE FRETE (MOCK)", lines)
        file_key = f"documents/labels/{order.id}.pdf"
        saved_key = storage.save(
            file_key=file_key,
            data=pdf_bytes,
            content_type="application/pdf",
        )

        return LabelResult(
            provider="mock",
            tracking_code=tracking,
            label_pdf_url=saved_key,
        )
