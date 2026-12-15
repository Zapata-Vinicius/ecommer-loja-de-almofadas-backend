"""Interface do provedor de frete (Shipping Adapter)."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
import uuid

if TYPE_CHECKING:
    from app.models.order import Order


class ShippingError(Exception):
    """Erro genérico ao consultar ou emitir frete."""


@dataclass(frozen=True)
class ShippingItemDimensions:
    variant_id: uuid.UUID
    quantity: int
    weight_grams: int
    height_cm: int
    width_cm: int
    length_cm: int


@dataclass(frozen=True)
class ShippingOption:
    service_code: str
    service_name: str
    price_cents: int
    estimated_days: int
    provider: str


@dataclass(frozen=True)
class LabelResult:
    provider: str
    tracking_code: str
    label_pdf_url: str


class ShippingProvider(Protocol):
    def quote_shipping(
        self,
        items_with_dimensions: list[ShippingItemDimensions],
        dest_zip_code: str,
    ) -> list[ShippingOption]: ...

    def create_label(self, order: "Order", nfe_key: str) -> LabelResult: ...
