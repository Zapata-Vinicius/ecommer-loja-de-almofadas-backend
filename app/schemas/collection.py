from datetime import datetime, timezone
from typing import Literal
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
from app.models.collection import Collection, CollectionMedia, CollectionProduct
from app.schemas.product import (
    PartialUpdate,
    ProductResponse,
    _normalize_and_validate_slug,
    _normalize_non_empty,
    resolve_catalog_image_url,
)
from app.services.storage.r2 import build_r2_public_url

INT4_MAX = 2_147_483_647

HomeLayout = Literal["full_bleed", "diptych"]
HomeMotion = Literal["none", "ken_burns", "lookbook_fade"]
HomeTextTone = Literal["light", "dark"]


def ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError("Data/hora fora do intervalo válido em UTC.") from exc


def _normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized if normalized else None


def resolve_collection_media_url(
    media: CollectionMedia, *, for_admin: bool = False
) -> str:
    if for_admin:
        return f"/api/v1/admin/collections/{media.collection_id}/media/{media.id}"
    if settings.storage_backend == "r2" and media.file_key.startswith(
        f"collections/{media.collection_id}/"
    ):
        return build_r2_public_url(settings.r2_public_base_url, media.file_key)
    public_path = f"/api/v1/collections/{media.collection_id}/media/{media.id}"
    base_url = settings.catalog_public_base_url.strip().rstrip("/")
    if base_url:
        return f"{base_url}{public_path}"
    return public_path


class CollectionMediaResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    url: str
    mime_type: str
    alt_text: str | None
    position: int
    created_at: datetime

    @classmethod
    def from_model(
        cls, media: CollectionMedia, *, for_admin: bool = False
    ) -> "CollectionMediaResponse":
        return cls(
            id=media.id,
            url=resolve_collection_media_url(media, for_admin=for_admin),
            mime_type=media.mime_type,
            alt_text=media.alt_text,
            position=media.position,
            created_at=media.created_at,
        )


class CollectionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=150)
    slug: str = Field(min_length=1, max_length=150)
    description: str | None = None
    active: bool = True
    featured_on_home: bool = False
    home_position: StrictInt = Field(default=0, ge=0, le=INT4_MAX)
    home_headline: str | None = Field(default=None, max_length=150)
    home_cta_label: str = Field(default="Ver coleção", min_length=1, max_length=60)
    home_layout: HomeLayout = "full_bleed"
    home_motion: HomeMotion = "none"
    home_text_tone: HomeTextTone = "light"
    starts_at: datetime | None = None
    ends_at: datetime | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _normalize_non_empty(value, "name")

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        return _normalize_and_validate_slug(value)

    @field_validator("home_cta_label")
    @classmethod
    def _validate_home_cta_label(cls, value: str) -> str:
        return _normalize_non_empty(value, "home_cta_label")

    @field_validator("home_headline")
    @classmethod
    def _validate_home_headline(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value)

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _normalize_dt(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _validate_date_window(self) -> "CollectionCreate":
        if (
            self.starts_at is not None
            and self.ends_at is not None
            and self.ends_at <= self.starts_at
        ):
            raise ValueError("ends_at deve ser posterior a starts_at.")
        return self


class CollectionUpdate(PartialUpdate):
    NULLABLE_FIELDS = frozenset(
        {"description", "home_headline", "starts_at", "ends_at"}
    )

    name: str | None = Field(default=None, min_length=1, max_length=150)
    slug: str | None = Field(default=None, min_length=1, max_length=150)
    description: str | None = None
    active: bool | None = None
    featured_on_home: bool | None = None
    home_position: StrictInt | None = Field(default=None, ge=0, le=INT4_MAX)
    home_headline: str | None = Field(default=None, max_length=150)
    home_cta_label: str | None = Field(default=None, min_length=1, max_length=60)
    home_layout: HomeLayout | None = None
    home_motion: HomeMotion | None = None
    home_text_tone: HomeTextTone | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_non_empty(value, "name")

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_and_validate_slug(value)

    @field_validator("home_cta_label")
    @classmethod
    def _validate_home_cta_label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_non_empty(value, "home_cta_label")

    @field_validator("home_headline")
    @classmethod
    def _validate_home_headline(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value)

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _normalize_dt(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _validate_date_window(self) -> "CollectionUpdate":
        if (
            self.starts_at is not None
            and self.ends_at is not None
            and self.ends_at <= self.starts_at
        ):
            raise ValueError("ends_at deve ser posterior a starts_at.")
        return self


class CollectionProductsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_ids: list[uuid.UUID]

    @field_validator("product_ids")
    @classmethod
    def _reject_duplicates(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("product_ids não pode conter duplicatas.")
        return value


class CollectionMediaUpdate(PartialUpdate):
    NULLABLE_FIELDS = frozenset({"alt_text"})

    alt_text: str | None = Field(default=None, max_length=200)
    position: StrictInt | None = Field(default=None, ge=0, le=INT4_MAX)

    @field_validator("alt_text")
    @classmethod
    def _validate_alt_text(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value)


class AdminCollectionProductSummary(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    active: bool
    position: int
    primary_image_url: str | None

    @classmethod
    def from_link(cls, link: CollectionProduct) -> "AdminCollectionProductSummary":
        product = link.product
        sorted_images = sorted(
            product.images,
            key=lambda img: (not img.is_primary, img.position, img.created_at),
        )
        primary_url = (
            resolve_catalog_image_url(sorted_images[0], for_admin=True)
            if sorted_images
            else None
        )
        return cls(
            id=product.id,
            name=product.name,
            slug=product.slug,
            active=product.active,
            position=link.position,
            primary_image_url=primary_url,
        )


def _sorted_media(
    media_items: list[CollectionMedia], *, for_admin: bool
) -> list[CollectionMediaResponse]:
    ordered = sorted(media_items, key=lambda m: (m.position, m.created_at))
    return [
        CollectionMediaResponse.from_model(m, for_admin=for_admin) for m in ordered
    ]


class AdminCollectionListItemResponse(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    description: str | None
    active: bool
    featured_on_home: bool
    home_position: int
    home_headline: str | None
    home_cta_label: str
    home_layout: HomeLayout
    home_motion: HomeMotion
    home_text_tone: HomeTextTone
    starts_at: datetime | None
    ends_at: datetime | None
    created_at: datetime
    updated_at: datetime
    media: list[CollectionMediaResponse] = Field(default_factory=list)
    products_count: int = 0

    @classmethod
    def from_collection(
        cls, collection: Collection, *, products_count: int
    ) -> "AdminCollectionListItemResponse":
        return cls(
            id=collection.id,
            name=collection.name,
            slug=collection.slug,
            description=collection.description,
            active=collection.active,
            featured_on_home=collection.featured_on_home,
            home_position=collection.home_position,
            home_headline=collection.home_headline,
            home_cta_label=collection.home_cta_label,
            home_layout=collection.home_layout,  # type: ignore[arg-type]
            home_motion=collection.home_motion,  # type: ignore[arg-type]
            home_text_tone=collection.home_text_tone,  # type: ignore[arg-type]
            starts_at=collection.starts_at,
            ends_at=collection.ends_at,
            created_at=collection.created_at,
            updated_at=collection.updated_at,
            media=_sorted_media(collection.media, for_admin=True),
            products_count=products_count,
        )


class AdminCollectionDetailResponse(AdminCollectionListItemResponse):
    products: list[AdminCollectionProductSummary] = Field(default_factory=list)

    @classmethod
    def from_collection_detail(
        cls, collection: Collection
    ) -> "AdminCollectionDetailResponse":
        ordered_links = sorted(collection.product_links, key=lambda link: link.position)
        products = [
            AdminCollectionProductSummary.from_link(link) for link in ordered_links
        ]
        return cls(
            id=collection.id,
            name=collection.name,
            slug=collection.slug,
            description=collection.description,
            active=collection.active,
            featured_on_home=collection.featured_on_home,
            home_position=collection.home_position,
            home_headline=collection.home_headline,
            home_cta_label=collection.home_cta_label,
            home_layout=collection.home_layout,  # type: ignore[arg-type]
            home_motion=collection.home_motion,  # type: ignore[arg-type]
            home_text_tone=collection.home_text_tone,  # type: ignore[arg-type]
            starts_at=collection.starts_at,
            ends_at=collection.ends_at,
            created_at=collection.created_at,
            updated_at=collection.updated_at,
            media=_sorted_media(collection.media, for_admin=True),
            products_count=len(products),
            products=products,
        )


class PublicHomeCollectionResponse(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    description: str | None
    home_position: int
    home_headline: str | None
    home_cta_label: str
    home_layout: HomeLayout
    home_motion: HomeMotion
    home_text_tone: HomeTextTone
    starts_at: datetime | None
    ends_at: datetime | None
    media: list[CollectionMediaResponse] = Field(default_factory=list)

    @classmethod
    def from_collection(
        cls, collection: Collection
    ) -> "PublicHomeCollectionResponse":
        return cls(
            id=collection.id,
            name=collection.name,
            slug=collection.slug,
            description=collection.description,
            home_position=collection.home_position,
            home_headline=collection.home_headline,
            home_cta_label=collection.home_cta_label,
            home_layout=collection.home_layout,  # type: ignore[arg-type]
            home_motion=collection.home_motion,  # type: ignore[arg-type]
            home_text_tone=collection.home_text_tone,  # type: ignore[arg-type]
            starts_at=collection.starts_at,
            ends_at=collection.ends_at,
            media=_sorted_media(collection.media, for_admin=False),
        )


class PublicCollectionDetailResponse(PublicHomeCollectionResponse):
    products: list[ProductResponse] = Field(default_factory=list)

    @classmethod
    def from_collection_detail(
        cls, collection: Collection
    ) -> "PublicCollectionDetailResponse":
        ordered_links = sorted(collection.product_links, key=lambda link: link.position)
        active_products = [
            ProductResponse.from_product(
                link.product,
                include_inactive_variants=False,
                for_admin=False,
            )
            for link in ordered_links
            if link.product.active
        ]
        return cls(
            id=collection.id,
            name=collection.name,
            slug=collection.slug,
            description=collection.description,
            home_position=collection.home_position,
            home_headline=collection.home_headline,
            home_cta_label=collection.home_cta_label,
            home_layout=collection.home_layout,  # type: ignore[arg-type]
            home_motion=collection.home_motion,  # type: ignore[arg-type]
            home_text_tone=collection.home_text_tone,  # type: ignore[arg-type]
            starts_at=collection.starts_at,
            ends_at=collection.ends_at,
            media=_sorted_media(collection.media, for_admin=False),
            products=active_products,
        )
