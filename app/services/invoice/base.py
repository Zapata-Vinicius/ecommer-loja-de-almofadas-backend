"""Interface do provedor de NF-e (Invoice Adapter)."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from app.models.shipment_invoice import NfeStatus

if TYPE_CHECKING:
    from app.models.order import Order, OrderItem
    from app.models.user import User


class InvoiceError(Exception):
    """Erro genérico ao emitir ou consultar NF-e em provedor externo."""


@dataclass(frozen=True)
class NfeResult:
    bling_order_id: str | None
    status: NfeStatus
    nfe_key: str | None
    nfe_pdf_url: str | None
    error: str | None = None


class InvoiceProvider(Protocol):
    def issue_nfe(
        self,
        order: "Order",
        items: list["OrderItem"],
        customer: "User",
    ) -> NfeResult: ...
