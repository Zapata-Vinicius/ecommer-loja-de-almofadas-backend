"""Regras de negócio de Coleções Editoriais e Vitrine da Home (Etapa 7A)."""

from datetime import datetime, timezone
import logging
from typing import Any
import uuid

from fastapi import HTTPException, UploadFile, status
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, contains_eager, selectinload
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.models.collection import Collection, CollectionMedia, CollectionProduct
from app.models.product import Product
from app.schemas.collection import (
    AdminCollectionDetailResponse,
    AdminCollectionListItemResponse,
    CollectionCreate,
    CollectionMediaResponse,
    CollectionMediaUpdate,
    CollectionProductsUpdate,
    CollectionUpdate,
    PublicCollectionDetailResponse,
    PublicHomeCollectionResponse,
    ensure_utc,
)
from app.services.image_optimizer import COLLECTION_MAX_SIDE, optimize_catalog_image
from app.services.storage_service import (
    StorageAdapter,
    StorageError,
    StorageObjectNotFoundError,
    StoragePathError,
    validate_storage_key,
)
from app.services.upload_service import WEBP_SPEC, read_upload_bounded

logger = logging.getLogger(__name__)

MAX_COLLECTION_MEDIA = 4
COLLECTION_SLUG_UNIQUE_CONSTRAINTS = frozenset(
    {"ix_collections_slug", "uq_collections_slug"}
)


def _error(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **extra},
    )


def _collection_media_prefix(collection_id: uuid.UUID) -> str:
    return f"collections/{collection_id}/"


def public_collection_visibility_clause(now_utc: datetime | None = None):
    now = now_utc if now_utc is not None else datetime.now(timezone.utc)
    return and_(
        Collection.active.is_(True),
        or_(Collection.starts_at.is_(None), Collection.starts_at <= now),
        or_(Collection.ends_at.is_(None), Collection.ends_at > now),
    )


def _handle_collection_integrity_error(exc: IntegrityError) -> HTTPException:
    constraint_name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
    if constraint_name in COLLECTION_SLUG_UNIQUE_CONSTRAINTS:
        return _error(
            status.HTTP_409_CONFLICT,
            "collection_slug_exists",
            "Collection slug already exists",
        )
    return _error(
        status.HTTP_409_CONFLICT,
        "collection_conflict",
        "Collection uniqueness conflict",
    )


def list_admin_collections(db: Session) -> list[AdminCollectionListItemResponse]:
    collections = db.scalars(
        select(Collection)
        .options(selectinload(Collection.media))
        .order_by(
            Collection.featured_on_home.desc(),
            Collection.home_position.asc(),
            Collection.created_at.desc(),
        )
    ).all()

    if not collections:
        return []

    counts_rows = db.execute(
        select(
            CollectionProduct.collection_id,
            func.count(CollectionProduct.product_id),
        ).group_by(CollectionProduct.collection_id)
    ).all()
    counts_by_collection: dict[uuid.UUID, int] = {
        collection_id: int(count) for collection_id, count in counts_rows
    }

    return [
        AdminCollectionListItemResponse.from_collection(
            collection,
            products_count=counts_by_collection.get(collection.id, 0),
        )
        for collection in collections
    ]


def get_admin_collection(
    db: Session, *, collection_id: uuid.UUID
) -> AdminCollectionDetailResponse:
    stmt = (
        select(Collection)
        .where(Collection.id == collection_id)
        .options(
            selectinload(Collection.media),
            selectinload(Collection.product_links)
            .selectinload(CollectionProduct.product)
            .selectinload(Product.images),
        )
    )
    collection = db.scalar(stmt)
    if collection is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_not_found",
            "Collection not found",
        )
    return AdminCollectionDetailResponse.from_collection_detail(collection)


def create_collection(
    db: Session, *, payload: CollectionCreate
) -> AdminCollectionDetailResponse:
    existing = db.scalar(
        select(Collection.id).where(Collection.slug == payload.slug)
    )
    if existing is not None:
        raise _error(
            status.HTTP_409_CONFLICT,
            "collection_slug_exists",
            "Collection slug already exists",
        )

    collection = Collection(**payload.model_dump())
    db.add(collection)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise _handle_collection_integrity_error(exc) from exc

    return get_admin_collection(db, collection_id=collection.id)


def update_collection(
    db: Session, *, collection_id: uuid.UUID, payload: CollectionUpdate
) -> AdminCollectionDetailResponse:
    collection = db.get(Collection, collection_id)
    if collection is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_not_found",
            "Collection not found",
        )

    updates = payload.model_dump(exclude_unset=True)
    if "slug" in updates and updates["slug"] != collection.slug:
        conflict = db.scalar(
            select(Collection.id).where(Collection.slug == updates["slug"])
        )
        if conflict is not None:
            raise _error(
                status.HTTP_409_CONFLICT,
                "collection_slug_exists",
                "Collection slug already exists",
            )

    effective_starts_at = ensure_utc(
        updates["starts_at"] if "starts_at" in updates else collection.starts_at
    )
    effective_ends_at = ensure_utc(
        updates["ends_at"] if "ends_at" in updates else collection.ends_at
    )
    if (
        effective_starts_at is not None
        and effective_ends_at is not None
        and effective_ends_at <= effective_starts_at
    ):
        raise _error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "invalid_collection_schedule",
            "ends_at deve ser posterior a starts_at.",
        )

    for field, value in updates.items():
        setattr(collection, field, value)
    collection.updated_at = datetime.now(timezone.utc)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise _handle_collection_integrity_error(exc) from exc

    return get_admin_collection(db, collection_id=collection.id)


def deactivate_collection(db: Session, *, collection_id: uuid.UUID) -> None:
    collection = db.get(Collection, collection_id)
    if collection is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_not_found",
            "Collection not found",
        )
    collection.active = False
    collection.featured_on_home = False
    collection.updated_at = datetime.now(timezone.utc)
    db.commit()


def replace_collection_products(
    db: Session, *, collection_id: uuid.UUID, payload: CollectionProductsUpdate
) -> AdminCollectionDetailResponse:
    locked_collection = db.scalar(
        select(Collection).where(Collection.id == collection_id).with_for_update()
    )
    if locked_collection is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_not_found",
            "Collection not found",
        )

    if payload.product_ids:
        existing_ids = set(
            db.scalars(
                select(Product.id)
                .where(Product.id.in_(payload.product_ids))
                .order_by(Product.id.asc())
                .with_for_update(read=True, key_share=True)
            ).all()
        )
        missing_ids = [pid for pid in payload.product_ids if pid not in existing_ids]
        if missing_ids:
            raise _error(
                status.HTTP_404_NOT_FOUND,
                "product_not_found",
                "Product not found",
            )

    try:
        db.execute(
            delete(CollectionProduct).where(
                CollectionProduct.collection_id == collection_id
            )
        )
        db.flush()

        for position, product_id in enumerate(payload.product_ids):
            db.add(
                CollectionProduct(
                    collection_id=collection_id,
                    product_id=product_id,
                    position=position,
                )
            )

        locked_collection.updated_at = datetime.now(timezone.utc)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        pgcode = getattr(exc.orig, "pgcode", None) or getattr(
            exc.orig, "sqlstate", None
        )
        if pgcode == "23503":
            raise _error(
                status.HTTP_404_NOT_FOUND,
                "product_not_found",
                "Product not found",
            ) from exc
        raise _handle_collection_integrity_error(exc) from exc

    return get_admin_collection(db, collection_id=collection_id)


async def upload_collection_media(
    db: Session,
    *,
    collection_id: uuid.UUID,
    file: UploadFile,
    storage: StorageAdapter,
    alt_text: str | None = None,
    position: int = 0,
    max_size_bytes: int | None = None,
) -> CollectionMediaResponse:
    limit = (
        max_size_bytes
        if max_size_bytes is not None
        else settings.upload_max_size_bytes
    )
    data = await read_upload_bounded(file, limit)
    data = await run_in_threadpool(
        optimize_catalog_image, data, file.filename, file.content_type, max_side=COLLECTION_MAX_SIDE
    )
    return await run_in_threadpool(
        _persist_collection_media, db, collection_id=collection_id, data=data,
        storage=storage, alt_text=alt_text, position=position,
    )


def _persist_collection_media(
    db: Session,
    *,
    collection_id: uuid.UUID,
    data: bytes,
    storage: StorageAdapter,
    alt_text: str | None,
    position: int,
) -> CollectionMediaResponse:
    normalized_alt = alt_text.strip() if alt_text is not None else None
    if normalized_alt == "":
        normalized_alt = None

    target_key: str | None = None
    saved_key: str | None = None
    storage_attempted = False
    committed = False
    try:
        # Lock obrigatório na linha da coleção antes de validar limite e tocar no storage.
        locked_collection = db.scalar(
            select(Collection).where(Collection.id == collection_id).with_for_update()
        )
        if locked_collection is None:
            raise _error(
                status.HTTP_404_NOT_FOUND,
                "collection_not_found",
                "Collection not found",
            )

        current_count = int(
            db.scalar(
                select(func.count(CollectionMedia.id)).where(
                    CollectionMedia.collection_id == collection_id
                )
            )
            or 0
        )
        if current_count >= MAX_COLLECTION_MEDIA:
            raise _error(
                status.HTTP_409_CONFLICT,
                "collection_media_limit_reached",
                f"Collection media limit of {MAX_COLLECTION_MEDIA} reached",
            )

        target_key = (
            f"{_collection_media_prefix(collection_id)}{uuid.uuid4()}.{WEBP_SPEC.canonical_ext}"
        )
        storage_attempted = True
        try:
            saved_key = storage.save(
                file_key=target_key,
                data=data,
                content_type=WEBP_SPEC.content_type,
            )
        except StorageError as exc:
            raise _error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "storage_unavailable",
                "Storage temporarily unavailable",
            ) from exc

        media = CollectionMedia(
            collection_id=collection_id,
            file_key=saved_key,
            mime_type=WEBP_SPEC.content_type,
            alt_text=normalized_alt,
            position=position,
        )
        db.add(media)
        locked_collection.updated_at = datetime.now(timezone.utc)
        db.commit()
        committed = True
        db.refresh(media)
    except Exception:
        if not committed:
            db.rollback()
            cleanup_key = saved_key or target_key
            if storage_attempted and cleanup_key is not None:
                try:
                    storage.delete(cleanup_key)
                except Exception:
                    logger.warning(
                        "Failed to clean up orphaned/partial collection media %s after error",
                        cleanup_key,
                    )
        raise

    return CollectionMediaResponse.from_model(media, for_admin=True)


def update_collection_media(
    db: Session,
    *,
    collection_id: uuid.UUID,
    media_id: uuid.UUID,
    payload: CollectionMediaUpdate,
) -> CollectionMediaResponse:
    locked_collection = db.scalar(
        select(Collection).where(Collection.id == collection_id).with_for_update()
    )
    if locked_collection is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_not_found",
            "Collection not found",
        )

    media = db.scalar(
        select(CollectionMedia).where(
            CollectionMedia.id == media_id,
            CollectionMedia.collection_id == collection_id,
        )
    )
    if media is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_media_not_found",
            "Collection media not found",
        )

    updates = payload.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(media, field, value)
    locked_collection.updated_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(media)
    return CollectionMediaResponse.from_model(media, for_admin=True)


def delete_collection_media(
    db: Session,
    *,
    collection_id: uuid.UUID,
    media_id: uuid.UUID,
    storage: StorageAdapter,
) -> None:
    collection_lock = select(Collection).where(Collection.id == collection_id).with_for_update()
    locked_collection = db.scalar(collection_lock)
    if locked_collection is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_not_found",
            "Collection not found",
        )

    media_query = select(CollectionMedia).where(
        CollectionMedia.id == media_id,
        CollectionMedia.collection_id == collection_id,
    )
    media = db.scalar(media_query)
    if media is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_media_not_found",
            "Collection media not found",
        )

    expected_prefix = _collection_media_prefix(collection_id)
    try:
        validated_key = validate_storage_key(media.file_key)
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

    mime_type = media.mime_type
    try:
        backup: bytes | None = storage.read(validated_key)
    except StorageObjectNotFoundError:
        backup = None
    except StorageError as exc:
        db.rollback()
        logger.warning("Failed to read collection media %s before deletion", media_id)
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "storage_unavailable",
            "Storage temporarily unavailable",
        ) from exc

    try:
        storage.delete(validated_key)
    except StorageError as exc:
        db.rollback()
        logger.warning("Failed to delete collection media %s from storage", media_id)
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "storage_delete_failed",
            "Could not delete collection media. Retry the request.",
        ) from exc

    try:
        db.delete(media)
        locked_collection.updated_at = datetime.now(timezone.utc)
        db.commit()
    except Exception:
        db.rollback()
        if backup is not None:
            try:
                # Restore only if the deletion did not commit and no retry removed the row.
                with db.begin():
                    if db.scalar(collection_lock) is not None and db.scalar(
                        media_query.where(CollectionMedia.file_key == validated_key)
                    ) is not None:
                        storage.save(validated_key, backup, mime_type)
            except Exception:
                logger.warning("Failed to restore collection media %s after database error", media_id)
        raise


def resolve_collection_media(
    db: Session,
    *,
    collection_id: uuid.UUID,
    media_id: uuid.UUID,
    require_public_visibility: bool,
) -> tuple[CollectionMedia, str]:
    stmt = (
        select(CollectionMedia)
        .join(Collection, Collection.id == CollectionMedia.collection_id)
        .where(
            CollectionMedia.id == media_id,
            CollectionMedia.collection_id == collection_id,
        )
    )
    if require_public_visibility:
        stmt = stmt.where(public_collection_visibility_clause())

    media = db.scalar(stmt)
    if media is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_media_not_found",
            "Collection media not found",
        )

    expected_prefix = _collection_media_prefix(collection_id)
    try:
        validated_key = validate_storage_key(media.file_key)
    except StoragePathError as exc:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_media_not_found",
            "Collection media not found",
        ) from exc

    if not validated_key.startswith(expected_prefix):
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_media_not_found",
            "Collection media not found",
        )

    return media, validated_key


def read_collection_media_storage(
    storage: StorageAdapter,
    *,
    file_key: str,
) -> bytes:
    try:
        return storage.read(file_key)
    except StorageObjectNotFoundError as exc:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_media_not_found",
            "Collection media not found",
        ) from exc
    except StorageError as exc:
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "storage_unavailable",
            "Storage temporarily unavailable",
        ) from exc


def read_collection_media_bytes(
    db: Session,
    *,
    collection_id: uuid.UUID,
    media_id: uuid.UUID,
    storage: StorageAdapter,
    require_public_visibility: bool,
) -> tuple[bytes, str]:
    media, validated_key = resolve_collection_media(
        db,
        collection_id=collection_id,
        media_id=media_id,
        require_public_visibility=require_public_visibility,
    )
    data = read_collection_media_storage(storage, file_key=validated_key)
    return data, media.mime_type


def list_public_home_collections(
    db: Session,
) -> list[PublicHomeCollectionResponse]:
    stmt = (
        select(Collection)
        .join(Collection.media)
        .where(
            public_collection_visibility_clause(),
            Collection.featured_on_home.is_(True),
        )
        .options(contains_eager(Collection.media))
        .execution_options(populate_existing=True)
        .order_by(
            Collection.home_position.asc(),
            Collection.created_at.desc(),
            CollectionMedia.position.asc(),
            CollectionMedia.created_at.asc(),
        )
    )
    collections = db.scalars(stmt).unique().all()
    return [
        PublicHomeCollectionResponse.from_collection(collection)
        for collection in collections
        if collection.media
    ]


def get_public_collection_by_slug(
    db: Session, *, slug: str
) -> PublicCollectionDetailResponse:
    stmt = (
        select(Collection)
        .where(
            Collection.slug == slug,
            public_collection_visibility_clause(),
        )
        .options(
            selectinload(Collection.media),
            selectinload(Collection.product_links)
            .selectinload(CollectionProduct.product)
            .selectinload(Product.variants),
            selectinload(Collection.product_links)
            .selectinload(CollectionProduct.product)
            .selectinload(Product.images),
        )
    )
    collection = db.scalar(stmt)
    if collection is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "collection_not_found",
            "Collection not found",
        )
    return PublicCollectionDetailResponse.from_collection_detail(collection)
