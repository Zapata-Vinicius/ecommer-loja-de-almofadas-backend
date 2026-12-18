import re
from typing import Any, ClassVar
import uuid

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)

from app.core.config import settings
from app.models.product import PrintMode, Product, ProductImage, ProductType
from app.services.storage.r2 import build_r2_public_url

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_VARIANT_WEIGHT_GRAMS = 100_000
MAX_VARIANT_DIMENSION_CM = 300


def _normalize_and_validate_slug(value: str) -> str:
    normalized = value.strip().lower()
    if not normalized or not SLUG_PATTERN.match(normalized):
        raise ValueError(
            "Slug deve conter apenas letras minúsculas, números e hífens (ex.: almofada-floral-45x45)."
        )
    return normalized


def _normalize_non_empty(value: str, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} não pode ser vazio.")
    return normalized


def resolve_catalog_image_url(
    image: ProductImage, *, for_admin: bool = False
) -> str:
    if for_admin:
        return f"/api/v1/admin/products/{image.product_id}/images/{image.id}"
    if settings.storage_backend == "r2" and image.file_key.startswith(
        f"catalog/products/{image.product_id}/"
    ):
        return build_r2_public_url(settings.r2_public_base_url, image.file_key)
    public_path = f"/api/v1/products/{image.product_id}/images/{image.id}"
    base_url = settings.catalog_public_base_url.strip().rstrip("/")
    if base_url:
        return f"{base_url}{public_path}"
    return public_path


class PartialUpdate(BaseModel):
    """Base para PATCH: campo omitido = não alterar; `null` só onde a coluna aceita NULL.

    Sem isso, `{"price_cents": null}` passaria na validação e estouraria
    NOT NULL no commit (500). Aqui vira 422.
    """

    model_config = ConfigDict(extra="forbid")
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
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(min_length=1, max_length=100)
    attributes: dict[str, Any]
    price_cents: StrictInt = Field(gt=0)
    stock_qty: StrictInt | None = Field(default=None, ge=0)
    weight_grams: StrictInt = Field(gt=0, le=MAX_VARIANT_WEIGHT_GRAMS)
    height_cm: StrictInt = Field(gt=0, le=MAX_VARIANT_DIMENSION_CM)
    width_cm: StrictInt = Field(gt=0, le=MAX_VARIANT_DIMENSION_CM)
    length_cm: StrictInt = Field(gt=0, le=MAX_VARIANT_DIMENSION_CM)
    active: bool = True

    @field_validator("sku")
    @classmethod
    def _validate_sku(cls, value: str) -> str:
        return _normalize_non_empty(value, "sku")


class ProductVariantUpdate(PartialUpdate):
    # stock_qty = NULL significa "sob encomenda" (distinto de 0 = esgotado).
    NULLABLE_FIELDS = frozenset({"stock_qty"})
    sku: str | None = Field(default=None, min_length=1, max_length=100)
    attributes: dict[str, Any] | None = None
    price_cents: StrictInt | None = Field(default=None, gt=0)
    stock_qty: StrictInt | None = Field(default=None, ge=0)
    weight_grams: StrictInt | None = Field(default=None, gt=0, le=MAX_VARIANT_WEIGHT_GRAMS)
    height_cm: StrictInt | None = Field(default=None, gt=0, le=MAX_VARIANT_DIMENSION_CM)
    width_cm: StrictInt | None = Field(default=None, gt=0, le=MAX_VARIANT_DIMENSION_CM)
    length_cm: StrictInt | None = Field(default=None, gt=0, le=MAX_VARIANT_DIMENSION_CM)
    active: bool | None = None

    @field_validator("sku")
    @classmethod
    def _validate_sku(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_non_empty(value, "sku")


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
    active: bool


class ProductImageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    variant_id: uuid.UUID | None = None
    url: str
    alt_text: str | None
    position: int
    is_primary: bool

    @classmethod
    def from_model(
        cls, image: ProductImage, *, for_admin: bool = False
    ) -> "ProductImageResponse":
        return cls(
            id=image.id,
            variant_id=image.variant_id,
            url=resolve_catalog_image_url(image, for_admin=for_admin),
            alt_text=image.alt_text,
            position=image.position,
            is_primary=image.is_primary,
        )


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    product_type: ProductType
    print_mode: PrintMode
    description: str
    customization_schema: dict[str, Any] | None = None
    production_days: StrictInt = Field(default=0, ge=0)
    active: bool = True
    variants: list[ProductVariantCreate] = Field(default_factory=list)

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        return _normalize_and_validate_slug(value)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _normalize_non_empty(value, "name")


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

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_and_validate_slug(value)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_non_empty(value, "name")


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
    images: list[ProductImageResponse] = Field(default_factory=list)

    @classmethod
    def from_product(
        cls,
        product: Product,
        *,
        include_inactive_variants: bool = False,
        for_admin: bool = False,
    ) -> "ProductResponse":
        variants = (
            product.variants
            if include_inactive_variants
            else [v for v in product.variants if v.active]
        )
        variant_ids = {variant.id for variant in variants}
        sorted_images = sorted(
            (
                image
                for image in product.images
                if for_admin or image.variant_id is None or image.variant_id in variant_ids
            ),
            key=lambda img: (not img.is_primary, img.position, img.created_at),
        )
        return cls(
            id=product.id,
            slug=product.slug,
            name=product.name,
            product_type=product.product_type,
            print_mode=product.print_mode,
            description=product.description,
            customization_schema=product.customization_schema,
            production_days=product.production_days,
            active=product.active,
            variants=[ProductVariantResponse.model_validate(v) for v in variants],
            images=[
                ProductImageResponse.from_model(img, for_admin=for_admin)
                for img in sorted_images
            ],
        )


class AdminProductListResponse(BaseModel):
    items: list[ProductResponse]
    total: int
    limit: int
    offset: int
