"""Implementação Mock do provedor de frete (Etapa 4A)."""

from typing import TYPE_CHECKING

from app.services.shipping.base import (
    LabelResult,
    ShippingItemDimensions,
    ShippingOption,
)

if TYPE_CHECKING:
    from app.models.order import Order

MOCK_PAC_OPTION = ShippingOption(
    service_code="mock_pac",
    service_name="PAC (Mock)",
    price_cents=1990,
    estimated_days=7,
    provider="mock",
)

MOCK_SEDEX_OPTION = ShippingOption(
    service_code="mock_sedex",
    service_name="SEDEX (Mock)",
    price_cents=3490,
    estimated_days=2,
    provider="mock",
)


class MockShippingProvider:
    """Provedor fictício determinístico para desenvolvimento e testes."""

    def quote_shipping(
        self,
        items_with_dimensions: list[ShippingItemDimensions],
        dest_zip_code: str,
    ) -> list[ShippingOption]:
        if not items_with_dimensions:
            return []
        return [MOCK_PAC_OPTION, MOCK_SEDEX_OPTION]

    def create_label(self, order: "Order", nfe_key: str) -> LabelResult:
        # Stub/Mock: emissão real de etiqueta entra no painel administrativo.
        tracking = f"MOCK{order.id.hex[:10].upper()}"
        return LabelResult(
            provider="mock",
            tracking_code=tracking,
            label_pdf_url=f"https://mock-shipping.local/labels/{order.id}.pdf",
        )
