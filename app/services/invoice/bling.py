"""Stub do provedor de NF-e Bling API v3 (Etapa 5A)."""

from typing import TYPE_CHECKING

from app.services.invoice.base import InvoiceError, NfeResult

if TYPE_CHECKING:
    from app.models.order import Order, OrderItem
    from app.models.user import User


class BlingInvoiceProvider:
    """Stub de integração Bling API v3 até configuração real em produção."""

    def issue_nfe(
        self,
        order: "Order",
        items: list["OrderItem"],
        customer: "User",
    ) -> NfeResult:
        raise InvoiceError("Integração Bling API v3 ainda não configurada.")
