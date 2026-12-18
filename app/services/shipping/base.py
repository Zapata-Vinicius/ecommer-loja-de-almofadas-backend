"""Interface do provedor de frete (Shipping Adapter)."""

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol
import uuid

if TYPE_CHECKING:
    from app.models.order import Order


class ShippingError(Exception):
    """Erro genérico ao consultar ou emitir frete."""


class ShippingRateLimitError(ShippingError):
    """Limite local ou do provedor excedido."""


@dataclass(frozen=True)
class ShippingItemDimensions:
    variant_id: uuid.UUID
    quantity: int
    weight_grams: int
    height_cm: int
    width_cm: int
    length_cm: int
    unit_price_cents: int = 0


def aggregate_items(items: list[ShippingItemDimensions]) -> list[ShippingItemDimensions]:
    grouped: dict[uuid.UUID, ShippingItemDimensions] = {}
    for item in items:
        previous = grouped.get(item.variant_id)
        grouped[item.variant_id] = (
            replace(item, quantity=previous.quantity + item.quantity) if previous else item
        )
    return list(grouped.values())


@dataclass(frozen=True)
class ShippingOption:
    service_code: str
    service_name: str
    price_cents: int
    estimated_days: int
    provider: str
    carrier: str = ""
    service_id: str = ""

    def __post_init__(self) -> None:
        if not self.service_id:
            object.__setattr__(self, "service_id", self.service_code)
        if not self.carrier:
            object.__setattr__(self, "carrier", self.provider)

    @property
    def delivery_days(self) -> int:
        return self.estimated_days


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
