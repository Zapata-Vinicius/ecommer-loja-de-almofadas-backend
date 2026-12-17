"""Regras de negócio do Painel Admin: catálogo, variantes e imagens (Etapa 6A)."""

import logging
from typing import Any
import uuid

from fastapi import HTTPException, UploadFile, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.models.product import PrintMode, Product, ProductImage, ProductType, ProductVariant
from app.schemas.product import (
    AdminProductListResponse,
    ProductCreate,
    ProductImageResponse,
    ProductResponse,
    ProductUpdate,
    ProductVariantCreate,
    ProductVariantResponse,
    ProductVariantUpdate,
)
from app.services.image_optimizer import PRODUCT_MAX_SIDE, optimize_catalog_image
from app.services.storage_service import (
    StorageAdapter,
    StorageError,
    StorageObjectNotFoundError,
    StoragePathError,
    validate_storage_key,
)
from app.services.upload_service import WEBP_SPEC, read_upload_bounded


logger = logging.getLogger(__name__)

SLUG_UNIQUE_CONSTRAINTS = frozenset({"ix_products_slug", "uq_products_slug"})
SKU_UNIQUE_CONSTRAINTS = frozenset({"uq_product_variants_sku", "ix_product_variants_sku"})


def _error(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **extra},
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _catalog_prefix(product_id: uuid.UUID) -> str:
    return f"catalog/products/{product_id}/"


def _handle_catalog_integrity_error(exc: IntegrityError) -> HTTPException:
    constraint_name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
    if constraint_name in SKU_UNIQUE_CONSTRAINTS:
        return _error(
            status.HTTP_409_CONFLICT,
            "variant_sku_exists",
            "Variant SKU already exists",
        )
    if constraint_name in SLUG_UNIQUE_CONSTRAINTS:
        return _error(
            status.HTTP_409_CONFLICT,
            "product_slug_exists",
            "Product slug already exists",
        )
    return _error(
        status.HTTP_409_CONFLICT,
        "catalog_conflict",
        "Catalog uniqueness conflict",
    )


def list_admin_products(
    db: Session,
    *,
    limit: int = 20,
    offset: int = 0,
    q: str | None = None,
    active: bool | None = None,
    product_type: ProductType | None = None,
    print_mode: PrintMode | None = None,
) -> AdminProductListResponse:
    conditions = []
    if active is not None:
        conditions.append(Product.active.is_(active))
    if product_type is not None:
        conditions.append(Product.product_type == product_type)
    if print_mode is not None:
        conditions.append(Product.print_mode == print_mode)
    if q is not None and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        conditions.append(
            or_(
                Product.name.ilike(pattern, escape="\\"),
                Product.slug.ilike(pattern, escape="\\"),
            )
        )

    count_stmt = select(func.count(Product.id))
    if conditions:
        count_stmt = count_stmt.where(*conditions)
    total = int(db.scalar(count_stmt) or 0)

    products_stmt = (
        select(Product)
        .options(selectinload(Product.variants), selectinload(Product.images))
        .order_by(Product.name.asc(), Product.id.asc())
        .limit(limit)
        .offset(offset)
    )
    if conditions:
        products_stmt = products_stmt.where(*conditions)

    products = db.scalars(products_stmt).all()
    return AdminProductListResponse(
        items=[
            ProductResponse.from_product(
                product, include_inactive_variants=True, for_admin=True
            )
            for product in products
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


def get_admin_product(db: Session, *, product_id: uuid.UUID) -> ProductResponse:
    stmt = (
        select(Product)
        .where(Product.id == product_id)
        .options(selectinload(Product.variants), selectinload(Product.images))
    )
    product = db.scalar(stmt)
    if product is None:
        raise _error(status.HTTP_404_NOT_FOUND, "product_not_found", "Product not found")
    return ProductResponse.from_product(
        product, include_inactive_variants=True, for_admin=True
    )


def create_product(db: Session, *, payload: ProductCreate) -> ProductResponse:
    existing = db.scalar(select(Product.id).where(Product.slug == payload.slug))
    if existing is not None:
        raise _error(
            status.HTTP_409_CONFLICT,
            "product_slug_exists",
            "Product slug already exists",
        )

    if payload.variants:
        requested_skus = [v.sku for v in payload.variants]
        if len(set(requested_skus)) != len(requested_skus):
            raise _error(
                status.HTTP_409_CONFLICT,
                "variant_sku_exists",
                "Duplicate variant SKU in payload",
            )
        existing_sku = db.scalar(
            select(ProductVariant.sku).where(ProductVariant.sku.in_(requested_skus)).limit(1)
        )
        if existing_sku is not None:
            raise _error(
                status.HTTP_409_CONFLICT,
                "variant_sku_exists",
                "Variant SKU already exists",
            )

    product_data = payload.model_dump(exclude={"variants"})
    product = Product(**product_data)
    for variant_payload in payload.variants:
        product.variants.append(ProductVariant(**variant_payload.model_dump()))

    db.add(product)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise _handle_catalog_integrity_error(exc) from exc

    return get_admin_product(db, product_id=product.id)


def update_product(
    db: Session, *, product_id: uuid.UUID, payload: ProductUpdate
) -> ProductResponse:
    stmt = (
        select(Product)
        .where(Product.id == product_id)
        .options(selectinload(Product.variants), selectinload(Product.images))
    )
    product = db.scalar(stmt)
    if product is None:
        raise _error(status.HTTP_404_NOT_FOUND, "product_not_found", "Product not found")

    updates = payload.model_dump(exclude_unset=True)
    if "slug" in updates and updates["slug"] != product.slug:
        conflict = db.scalar(select(Product.id).where(Product.slug == updates["slug"]))
        if conflict is not None:
            raise _error(
                status.HTTP_409_CONFLICT,
                "product_slug_exists",
                "Product slug already exists",
            )

    for field, value in updates.items():
        setattr(product, field, value)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise _handle_catalog_integrity_error(exc) from exc

    return get_admin_product(db, product_id=product.id)


def deactivate_product(db: Session, *, product_id: uuid.UUID) -> None:
    product = db.get(Product, product_id)
    if product is None:
        raise _error(status.HTTP_404_NOT_FOUND, "product_not_found", "Product not found")
    product.active = False
    db.commit()


def create_variant(
    db: Session, *, product_id: uuid.UUID, payload: ProductVariantCreate
) -> ProductVariantResponse:
    product = db.get(Product, product_id)
    if product is None:
        raise _error(status.HTTP_404_NOT_FOUND, "product_not_found", "Product not found")

    existing = db.scalar(
        select(ProductVariant.id).where(ProductVariant.sku == payload.sku)
    )
    if existing is not None:
        raise _error(
            status.HTTP_409_CONFLICT,
            "variant_sku_exists",
            "Variant SKU already exists",
        )

    variant = ProductVariant(product_id=product_id, **payload.model_dump())
    db.add(variant)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise _handle_catalog_integrity_error(exc) from exc

    db.refresh(variant)
    return ProductVariantResponse.model_validate(variant)


def update_variant(
    db: Session,
    *,
    variant_id: uuid.UUID,
    payload: ProductVariantUpdate,
    product_id: uuid.UUID | None = None,
) -> ProductVariantResponse:
    variant = db.get(ProductVariant, variant_id)
    if variant is None or (product_id is not None and variant.product_id != product_id):
        raise _error(status.HTTP_404_NOT_FOUND, "variant_not_found", "Variant not found")

    updates = payload.model_dump(exclude_unset=True)
    if "sku" in updates and updates["sku"] != variant.sku:
        conflict = db.scalar(
            select(ProductVariant.id).where(ProductVariant.sku == updates["sku"])
        )
        if conflict is not None:
            raise _error(
                status.HTTP_409_CONFLICT,
                "variant_sku_exists",
                "Variant SKU already exists",
            )

    for field, value in updates.items():
        setattr(variant, field, value)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise _handle_catalog_integrity_error(exc) from exc

    db.refresh(variant)
    return ProductVariantResponse.model_validate(variant)


def delete_variant(db: Session, *, variant_id: uuid.UUID) -> None:
    variant = db.get(ProductVariant, variant_id)
    if variant is None:
        raise _error(status.HTTP_404_NOT_FOUND, "variant_not_found", "Variant not found")

    variant.active = False
    db.commit()


async def upload_product_image(
    db: Session,
    *,
    product_id: uuid.UUID,
    file: UploadFile,
    storage: StorageAdapter,
    alt_text: str | None = None,
    position: int = 0,
    is_primary: bool = False,
    variant_id: uuid.UUID | None = None,
    max_size_bytes: int | None = None,
) -> ProductImageResponse:
    # Fast-fail antes de ler o stream se o produto não existe.
    await run_in_threadpool(_check_upload_product, db, product_id, variant_id)
    limit = max_size_bytes if max_size_bytes is not None else settings.upload_max_size_bytes
    data = await read_upload_bounded(file, limit)
    data = await run_in_threadpool(
        optimize_catalog_image, data, file.filename, file.content_type, max_side=PRODUCT_MAX_SIDE
    )
    return await run_in_threadpool(
        _persist_product_image, db, product_id=product_id, data=data, storage=storage,
        alt_text=alt_text, position=position, is_primary=is_primary, variant_id=variant_id,
    )


def _check_upload_product(
    db: Session, product_id: uuid.UUID, variant_id: uuid.UUID | None
) -> None:
    exists = db.scalar(select(Product.id).where(Product.id == product_id))
    if exists is None:
        raise _error(status.HTTP_404_NOT_FOUND, "product_not_found", "Product not found")

    if variant_id is not None and db.scalar(
        select(ProductVariant.id).where(
            ProductVariant.id == variant_id, ProductVariant.product_id == product_id
        )
    ) is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "variant_not_found",
            "Variant not found",
        )


def _persist_product_image(
    db: Session,
    *,
    product_id: uuid.UUID,
    data: bytes,
    storage: StorageAdapter,
    alt_text: str | None,
    position: int,
    is_primary: bool,
    variant_id: uuid.UUID | None,
) -> ProductImageResponse:
    normalized_alt = alt_text.strip() if alt_text is not None else None
    if normalized_alt == "":
        normalized_alt = None

    file_key: str | None = None
    saved_key: str | None = None
    committed = False
    try:
        # Lock na linha do produto serializa validações e alternância de is_primary contra race conditions.
        locked_product = db.scalar(
            select(Product).where(Product.id == product_id).with_for_update()
        )
        if locked_product is None:
            raise _error(
                status.HTTP_404_NOT_FOUND, "product_not_found", "Product not found"
            )

        if variant_id is not None:
            variant_exists = db.scalar(
                select(ProductVariant.id).where(
                    ProductVariant.id == variant_id,
                    ProductVariant.product_id == product_id,
                )
            )
            if variant_exists is None:
                raise _error(
                    status.HTTP_404_NOT_FOUND,
                    "variant_not_found",
                    "Variant not found",
                )

        file_key = f"{_catalog_prefix(product_id)}{uuid.uuid4()}.{WEBP_SPEC.canonical_ext}"
        try:
            saved_key = storage.save(
                file_key=file_key,
                data=data,
                content_type=WEBP_SPEC.content_type,
            )
        except StorageError as exc:
            raise _error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "storage_unavailable",
                "Storage temporarily unavailable",
            ) from exc

        has_primary = (
            db.scalar(
                select(ProductImage.id)
                .where(
                    ProductImage.product_id == product_id,
                    ProductImage.is_primary.is_(True),
                )
                .limit(1)
            )
            is not None
        )
        effective_is_primary = is_primary or not has_primary

        if effective_is_primary and has_primary:
            db.execute(
                update(ProductImage)
                .where(
                    ProductImage.product_id == product_id,
                    ProductImage.is_primary.is_(True),
                )
                .values(is_primary=False)
            )
            db.flush()

        image = ProductImage(
            product_id=product_id,
            variant_id=variant_id,
            file_key=saved_key,
            content_type=WEBP_SPEC.content_type,
            alt_text=normalized_alt,
            position=position,
            is_primary=effective_is_primary,
        )
        db.add(image)
        db.commit()
        committed = True
        db.refresh(image)
    except Exception:
        if not committed:
            db.rollback()
            cleanup_key = saved_key or file_key
            if cleanup_key is not None:
                try:
                    storage.delete(cleanup_key)
                except StorageError:
                    logger.warning(
                        "Failed to clean up incomplete catalog image %s",
                        cleanup_key,
                    )
        raise

    return ProductImageResponse.from_model(image, for_admin=True)


def delete_product_image(
    db: Session,
    *,
    product_id: uuid.UUID,
    image_id: uuid.UUID,
    storage: StorageAdapter,
) -> None:
    # Lock na linha do produto serializa promoção automática de is_primary.
    locked_product = db.scalar(
        select(Product).where(Product.id == product_id).with_for_update()
    )
    if locked_product is None:
        raise _error(status.HTTP_404_NOT_FOUND, "product_not_found", "Product not found")

    image = db.scalar(
        select(ProductImage).where(
            ProductImage.id == image_id,
            ProductImage.product_id == product_id,
        )
    )
    if image is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "product_image_not_found",
            "Product image not found",
        )

    expected_prefix = _catalog_prefix(product_id)
    try:
        validated_key = validate_storage_key(image.file_key)
    except StoragePathError as exc:
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "storage_unavailable",
            "Storage temporarily unavailable",
        ) from exc

    if not validated_key.startswith(expected_prefix):
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "storage_unavailable",
            "Storage temporarily unavailable",
        )

    was_primary = image.is_primary
    content_type = image.content_type

    # 1) Backup dos bytes atuais para ação compensatória caso o db.commit() falhe.
    try:
        backup_bytes: bytes | None = storage.read(validated_key)
    except StorageObjectNotFoundError:
        backup_bytes = None
    except StorageError as exc:
        db.rollback()
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "storage_unavailable",
            "Storage temporarily unavailable",
        ) from exc

    # 2) Remoção e eventual promoção de capa na sessão antes de tocar no storage.
    db.delete(image)
    db.flush()

    if was_primary:
        next_image = db.scalar(
            select(ProductImage)
            .where(ProductImage.product_id == product_id)
            .order_by(ProductImage.position.asc(), ProductImage.created_at.asc())
            .limit(1)
        )
        if next_image is not None:
            next_image.is_primary = True
        db.flush()

    # 3) Remove do storage antes do commit; se falhar, rollback e 503.
    try:
        storage.delete(validated_key)
    except StorageError as exc:
        db.rollback()
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "storage_unavailable",
            "Storage temporarily unavailable",
        ) from exc

    # 4) Confirma no banco; se o commit falhar, restaura o arquivo sob lock em best-effort.
    try:
        db.commit()
    except Exception:
        db.rollback()
        if backup_bytes is not None:
            try:
                locked = db.scalar(
                    select(Product.id)
                    .where(Product.id == product_id)
                    .with_for_update()
                )
                if locked is not None:
                    still_exists = db.scalar(
                        select(ProductImage.id).where(
                            ProductImage.id == image_id,
                            ProductImage.product_id == product_id,
                            ProductImage.file_key == validated_key,
                        )
                    )
                    if still_exists is not None:
                        storage.save(
                            file_key=validated_key,
                            data=backup_bytes,
                            content_type=content_type,
                        )
            except Exception:
                logger.warning(
                    "Failed to restore catalog image %s after DB commit error",
                    validated_key,
                )
            finally:
                try:
                    db.rollback()
                except Exception:
                    pass
        raise


def resolve_product_image(
    db: Session,
    *,
    product_id: uuid.UUID,
    image_id: uuid.UUID,
    require_active_product: bool,
) -> tuple[ProductImage, str]:
    stmt = (
        select(ProductImage)
        .join(Product, Product.id == ProductImage.product_id)
        .where(
            ProductImage.id == image_id,
            ProductImage.product_id == product_id,
        )
    )
    if require_active_product:
        active_image_variant = (
            select(ProductVariant.id)
            .where(
                ProductVariant.id == ProductImage.variant_id,
                ProductVariant.product_id == product_id,
                ProductVariant.active.is_(True),
            )
            .exists()
        )
        stmt = stmt.where(
            Product.active.is_(True),
            or_(ProductImage.variant_id.is_(None), active_image_variant),
        )

    image = db.scalar(stmt)
    if image is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "product_image_not_found",
            "Product image not found",
        )

    expected_prefix = _catalog_prefix(product_id)
    try:
        validated_key = validate_storage_key(image.file_key)
    except StoragePathError as exc:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "product_image_not_found",
            "Product image not found",
        ) from exc

    if not validated_key.startswith(expected_prefix):
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "product_image_not_found",
            "Product image not found",
        )

    return image, validated_key


def read_product_image_storage(
    storage: StorageAdapter,
    *,
    file_key: str,
) -> bytes:
    try:
        return storage.read(file_key)
    except StorageObjectNotFoundError as exc:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "product_image_not_found",
            "Product image not found",
        ) from exc
    except StorageError as exc:
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "storage_unavailable",
            "Storage temporarily unavailable",
        ) from exc


def read_product_image_bytes(
    db: Session,
    *,
    product_id: uuid.UUID,
    image_id: uuid.UUID,
    storage: StorageAdapter,
    require_active_product: bool,
) -> tuple[bytes, str]:
    image, validated_key = resolve_product_image(
        db,
        product_id=product_id,
        image_id=image_id,
        require_active_product=require_active_product,
    )
    data = read_product_image_storage(storage, file_key=validated_key)
    return data, image.content_type
