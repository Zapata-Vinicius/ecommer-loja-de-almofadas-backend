from datetime import datetime
from typing import Any
import uuid

from pydantic import BaseModel, ConfigDict, Field, StrictInt, computed_field, model_validator

from app.models.order import FulfillmentStatus, PaymentStatus
from app.models.product import PrintMode

MAX_ITEMS_PER_ORDER = 50
MAX_QUANTITY_PER_ITEM = 99
INT32_MAX = 2_147_483_647  # limite da coluna INTEGER do PostgreSQL


class OrderItemCreate(BaseModel):
    # extra="forbid": preço/total enviados pelo cliente são rejeitados (422).
    model_config = ConfigDict(extra="forbid")

    product_id: uuid.UUID
    variant_id: uuid.UUID
    quantity: StrictInt = Field(ge=1, le=MAX_QUANTITY_PER_ITEM)
    custom_file_key: str | None = Field(default=None, min_length=1, max_length=1024)


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    address_id: uuid.UUID
    shipping_service_id: str | None = Field(default=None, min_length=1, max_length=64)
    shipping_service_code: str | None = Field(default=None, min_length=1, max_length=64)
    items: list[OrderItemCreate] = Field(min_length=1, max_length=MAX_ITEMS_PER_ORDER)

    @model_validator(mode="after")
    def _resolve_shipping_service(self) -> "OrderCreate":
        sid = self.shipping_service_id
        scode = self.shipping_service_code
        if not sid and not scode:
            raise ValueError("shipping_service_id is required")
        if {"shipping_service_id", "shipping_service_code"} <= self.model_fields_set and sid != scode:
            raise ValueError("shipping_service_id and shipping_service_code must match")
        resolved = sid or scode
        self.shipping_service_id = resolved
        self.shipping_service_code = resolved
        return self


class OrderItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    product_id: uuid.UUID
    variant_id: uuid.UUID
    product_name: str = Field(validation_alias="product_name_snapshot")
    sku: str = Field(validation_alias="sku_snapshot")
    variant_attributes: dict[str, Any] = Field(
        validation_alias="variant_attributes_snapshot"
    )
    print_mode: PrintMode = Field(validation_alias="print_mode_snapshot")
    quantity: int
    unit_price_cents: int
    custom_file_key: str | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def line_total_cents(self) -> int:
        return self.unit_price_cents * self.quantity


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    payment_status: PaymentStatus
    fulfillment_status: FulfillmentStatus
    subtotal_cents: int
    shipping_cents: int
    total_cents: int
    shipping_provider: str | None = None
    shipping_service_id: str | None = None
    shipping_service_code: str | None
    shipping_service_name: str | None
    shipping_carrier: str | None = None
    shipping_estimated_days: int | None
    shipping_address: dict[str, Any] = Field(
        validation_alias="shipping_address_snapshot"
    )
    created_at: datetime
    paid_at: datetime | None
    items: list[OrderItemResponse]


class OrderSummaryResponse(BaseModel):
    id: uuid.UUID
    payment_status: PaymentStatus
    fulfillment_status: FulfillmentStatus
    total_cents: int
    item_count: int
    created_at: datetime


class OrderListResponse(BaseModel):
    items: list[OrderSummaryResponse]
    total: int
    limit: int
    offset: int
