import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.db.session import get_db
from app.models.product import Product
from app.schemas.product import ProductResponse
from app.services import admin_product_service
from app.services.storage.r2 import build_r2_public_url
from app.services.storage_service import StorageAdapter, get_storage_adapter_dep

router = APIRouter(tags=["products"])


def redirect_catalog_media(file_key: str) -> RedirectResponse | None:
    if settings.storage_backend == "r2":
        return RedirectResponse(
            build_r2_public_url(settings.r2_public_base_url, file_key),
            headers={"Cache-Control": "no-store"},
        )
    return None


@router.get("/products", response_model=list[ProductResponse])
def list_active_products(db: Session = Depends(get_db)) -> list[ProductResponse]:
    stmt = (
        select(Product)
        .where(Product.active.is_(True))
        .options(selectinload(Product.variants), selectinload(Product.images))
        .order_by(Product.name.asc())
    )
    products = db.scalars(stmt).all()
    return [
        ProductResponse.from_product(
            product, include_inactive_variants=False, for_admin=False
        )
        for product in products
    ]


@router.get("/products/{slug}", response_model=ProductResponse)
def get_active_product_by_slug(
    slug: str,
    db: Session = Depends(get_db),
) -> ProductResponse:
    stmt = (
        select(Product)
        .where(Product.slug == slug, Product.active.is_(True))
        .options(selectinload(Product.variants), selectinload(Product.images))
    )
    product = db.scalar(stmt)
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    return ProductResponse.from_product(
        product, include_inactive_variants=False, for_admin=False
    )


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    for raw_tag in if_none_match.split(","):
        tag = raw_tag.strip()
        if tag == "*":
            return True
        if tag.startswith("W/"):
            tag = tag[2:].strip()
        if tag == etag:
            return True
    return False


@router.get("/products/{product_id}/images/{image_id}")
def get_public_product_image(
    product_id: uuid.UUID,
    image_id: uuid.UUID,
    if_none_match: str | None = Header(default=None),
    db: Session = Depends(get_db),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Response:
    image, validated_key = admin_product_service.resolve_product_image(
        db,
        product_id=product_id,
        image_id=image_id,
        require_active_product=True,
    )
    if redirect := redirect_catalog_media(validated_key):
        return redirect
    etag = f'"{image.id}"'
    if _etag_matches(if_none_match, etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={
                "Cache-Control": "public, no-cache",
                "ETag": etag,
            },
        )

    data = admin_product_service.read_product_image_storage(
        storage,
        file_key=validated_key,
    )
    return Response(
        content=data,
        media_type=image.content_type,
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "public, no-cache",
            "ETag": etag,
            "X-Content-Type-Options": "nosniff",
        },
    )
