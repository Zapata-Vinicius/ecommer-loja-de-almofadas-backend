import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.session import get_db
from app.models.product import Product
from app.schemas.product import ProductResponse
from app.services import admin_product_service
from app.services.storage_service import StorageAdapter, get_storage_adapter_dep

router = APIRouter(tags=["products"])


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


@router.get("/products/{product_id}/images/{image_id}")
def get_public_product_image(
    product_id: uuid.UUID,
    image_id: uuid.UUID,
    db: Session = Depends(get_db),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Response:
    data, content_type = admin_product_service.read_product_image_bytes(
        db,
        product_id=product_id,
        image_id=image_id,
        storage=storage,
        require_active_product=True,
    )
    return Response(
        content=data,
        media_type=content_type,
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )
