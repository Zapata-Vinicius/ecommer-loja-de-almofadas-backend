import uuid

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from app.schemas.address import ZIP_CODE_PATTERN
from app.schemas.order import MAX_ITEMS_PER_ORDER, MAX_QUANTITY_PER_ITEM


class ShippingQuoteItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_id: uuid.UUID
    quantity: StrictInt = Field(ge=1, le=MAX_QUANTITY_PER_ITEM)


class ShippingQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    dest_zip_code: str
    items: list[ShippingQuoteItem] = Field(min_length=1, max_length=MAX_ITEMS_PER_ORDER)

    @field_validator("items")
    @classmethod
    def limit_units(cls, items: list[ShippingQuoteItem]) -> list[ShippingQuoteItem]:
        if sum(item.quantity for item in items) > 100:
            raise ValueError("Shipping quotes are limited to 100 units")
        return items

    @field_validator("dest_zip_code")
    @classmethod
    def validate_and_normalize_zip_code(cls, value: str) -> str:
        if not ZIP_CODE_PATTERN.fullmatch(value):
            raise ValueError("dest_zip_code must match 00000-000 or 00000000")
        return value.replace("-", "")


class ShippingOptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    service_id: str
    service_code: str
    carrier: str
    service_name: str
    price_cents: int
    delivery_days: int
    estimated_days: int
    provider: str


class ShippingQuoteResponse(BaseModel):
    dest_zip_code: str
    options: list[ShippingOptionResponse]
