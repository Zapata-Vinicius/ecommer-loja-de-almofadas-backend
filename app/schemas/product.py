from typing import Any, ClassVar
import uuid

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from app.models.product import PrintMode, ProductType


class PartialUpdate(BaseModel):
    """Base para PATCH: campo omitido = não alterar; `null` só onde a coluna aceita NULL.

    Sem isso, `{"price_cents": null}` passaria na validação e estouraria
    NOT NULL no commit (500). Aqui vira 422.
    """

    NULLABLE_FIELDS: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def _reject_null_for_non_nullable(self) -> "PartialUpdate":
        invalid = sorted(
            name
            for name in self.model_fields_set - self.NULLABLE_FIELDS
            if getattr(self, name) is None
        )
        if invalid:
            raise ValueError(
                "Os campos a seguir não aceitam null (omita-os para não alterar): "
                + ", ".join(invalid)
            )
        return self


class ProductVariantCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    attributes: dict[str, Any]
    price_cents: StrictInt = Field(ge=0)
    stock_qty: StrictInt | None = Field(default=None, ge=0)
    weight_grams: StrictInt = Field(gt=0)
    height_cm: StrictInt = Field(gt=0)
    width_cm: StrictInt = Field(gt=0)
    length_cm: StrictInt = Field(gt=0)


class ProductVariantUpdate(PartialUpdate):
    # stock_qty = NULL significa "sob encomenda" (distinto de 0 = esgotado).
    NULLABLE_FIELDS = frozenset({"stock_qty"})
    sku: str | None = Field(default=None, min_length=1, max_length=100)
    attributes: dict[str, Any] | None = None
    price_cents: StrictInt | None = Field(default=None, ge=0)
    stock_qty: StrictInt | None = Field(default=None, ge=0)
    weight_grams: StrictInt | None = Field(default=None, gt=0)
    height_cm: StrictInt | None = Field(default=None, gt=0)
    width_cm: StrictInt | None = Field(default=None, gt=0)
    length_cm: StrictInt | None = Field(default=None, gt=0)


class ProductVariantResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    sku: str
    attributes: dict[str, Any]
    price_cents: int
    stock_qty: int | None
    weight_grams: int
    height_cm: int
    width_cm: int
    length_cm: int


class ProductCreate(BaseModel):
    slug: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    product_type: ProductType
    print_mode: PrintMode
    description: str
    customization_schema: dict[str, Any] | None = None
    production_days: StrictInt = Field(default=0, ge=0)
    active: bool = True


class ProductUpdate(PartialUpdate):
    NULLABLE_FIELDS = frozenset({"customization_schema"})
    slug: str | None = Field(default=None, min_length=1, max_length=255)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    product_type: ProductType | None = None
    print_mode: PrintMode | None = None
    description: str | None = None
    customization_schema: dict[str, Any] | None = None
    production_days: StrictInt | None = Field(default=None, ge=0)
    active: bool | None = None


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str
    product_type: ProductType
    print_mode: PrintMode
    description: str
    customization_schema: dict[str, Any] | None
    production_days: int
    active: bool
    variants: list[ProductVariantResponse] = Field(default_factory=list)
