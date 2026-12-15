from datetime import datetime
from typing import Any
import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.models.order import FulfillmentStatus, Order, PaymentStatus
from app.models.shipment_invoice import LabelStatus, NfeStatus, ShipmentAndInvoice
from app.schemas.order import OrderItemResponse


class AdminOrderCustomerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    email: str
    cpf_cnpj: str
    phone: str


class AdminShipmentInvoiceResponse(BaseModel):
    bling_order_id: str | None
    nfe_status: NfeStatus
    nfe_key: str | None
    has_nfe_pdf: bool
    shipping_provider: str | None
    label_status: LabelStatus
    tracking_code: str | None
    has_label_pdf: bool
    last_error: str | None
    updated_at: datetime

    @classmethod
    def from_model(cls, record: ShipmentAndInvoice) -> "AdminShipmentInvoiceResponse":
        return cls(
            bling_order_id=record.bling_order_id,
            nfe_status=record.nfe_status,
            nfe_key=record.nfe_key,
            has_nfe_pdf=bool(record.nfe_pdf_url),
            shipping_provider=record.shipping_provider,
            label_status=record.label_status,
            tracking_code=record.tracking_code,
            has_label_pdf=bool(record.label_pdf_url),
            last_error=record.last_error,
            updated_at=record.updated_at,
        )


class AdminOrderSummaryResponse(BaseModel):
    id: uuid.UUID
    customer_name: str
    customer_email: str
    payment_status: PaymentStatus
    fulfillment_status: FulfillmentStatus
    total_cents: int
    item_count: int
    has_custom_items: bool
    nfe_status: NfeStatus | None
    label_status: LabelStatus | None
    tracking_code: str | None
    created_at: datetime


class AdminOrderListResponse(BaseModel):
    items: list[AdminOrderSummaryResponse]
    total: int
    limit: int
    offset: int


class AdminOrderDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    payment_status: PaymentStatus
    fulfillment_status: FulfillmentStatus
    payment_provider: str | None
    external_payment_id: str | None
    subtotal_cents: int
    shipping_cents: int
    total_cents: int
    shipping_service_code: str | None
    shipping_service_name: str | None
    shipping_estimated_days: int | None
    shipping_address: dict[str, Any] = Field(
        validation_alias="shipping_address_snapshot"
    )
    created_at: datetime
    paid_at: datetime | None
    customer: AdminOrderCustomerResponse
    items: list[OrderItemResponse]
    shipment_and_invoice: AdminShipmentInvoiceResponse | None

    @classmethod
    def from_order(cls, order: Order) -> "AdminOrderDetailResponse":
        shipment_invoice = (
            AdminShipmentInvoiceResponse.from_model(order.shipment_and_invoice)
            if order.shipment_and_invoice is not None
            else None
        )
        return cls(
            id=order.id,
            payment_status=order.payment_status,
            fulfillment_status=order.fulfillment_status,
            payment_provider=order.payment_provider,
            external_payment_id=order.external_payment_id,
            subtotal_cents=order.subtotal_cents,
            shipping_cents=order.shipping_cents,
            total_cents=order.total_cents,
            shipping_service_code=order.shipping_service_code,
            shipping_service_name=order.shipping_service_name,
            shipping_estimated_days=order.shipping_estimated_days,
            shipping_address_snapshot=order.shipping_address_snapshot,
            created_at=order.created_at,
            paid_at=order.paid_at,
            customer=AdminOrderCustomerResponse.model_validate(order.user),
            items=[OrderItemResponse.model_validate(item) for item in order.items],
            shipment_and_invoice=shipment_invoice,
        )


class FulfillmentUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fulfillment_status: FulfillmentStatus
