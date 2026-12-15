"""Implementação Mock do provedor de NF-e / Bling (Etapa 5A)."""

from typing import TYPE_CHECKING
import uuid

from app.models.shipment_invoice import NfeStatus
from app.services.invoice.base import NfeResult
from app.services.pdf_utils import build_simple_pdf
from app.services.storage_service import StorageAdapter

if TYPE_CHECKING:
    from app.models.order import Order, OrderItem
    from app.models.user import User

# Prefixo de 25 dígitos (UF 35 + AAMM + CNPJ mock + modelo 55 + série 001).
_MOCK_NFE_PREFIX = "3526120000000000000055001"


def generate_mock_nfe_key(order_id: uuid.UUID) -> str:
    """Gera uma chave numérica determinística de 44 dígitos para o pedido."""
    suffix = f"{order_id.int % (10**19):019d}"
    return f"{_MOCK_NFE_PREFIX}{suffix}"


class MockInvoiceProvider:
    """Provedor fictício de NF-e que persiste PDF dummy de DANFE no Object Storage."""

    def __init__(self, storage: StorageAdapter) -> None:
        self._storage = storage

    def issue_nfe(
        self,
        order: "Order",
        items: list["OrderItem"],
        customer: "User",
    ) -> NfeResult:
        nfe_key = generate_mock_nfe_key(order.id)
        bling_order_id = f"MOCK-BLING-{order.id.hex[:12].upper()}"

        total_reais = order.total_cents / 100
        lines = [
            f"Pedido: {order.id}",
            f"Bling Order ID: {bling_order_id}",
            f"Chave NF-e: {nfe_key}",
            f"Destinatario: {customer.name} ({customer.email})",
            f"CPF/CNPJ: {customer.cpf_cnpj}",
            f"Itens: {len(items)}",
            f"Total: R$ {total_reais:.2f}",
            "Documento simulado (MockInvoiceProvider - sem valor fiscal).",
        ]
        pdf_bytes = build_simple_pdf("DANFE SIMULADA (MOCK)", lines)
        file_key = f"documents/nfe/{order.id}.pdf"
        saved_key = self._storage.save(
            file_key=file_key,
            data=pdf_bytes,
            content_type="application/pdf",
        )

        return NfeResult(
            bling_order_id=bling_order_id,
            status=NfeStatus.AUTHORIZED,
            nfe_key=nfe_key,
            nfe_pdf_url=saved_key,
            error=None,
        )
