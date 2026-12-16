import uuid

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.db.session import get_db
from app.models.product import PrintMode, ProductType
from app.models.user import User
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
from app.services import admin_product_service
from app.services.storage_service import StorageAdapter, get_storage_adapter_dep

router = APIRouter(
    tags=["admin-products"],
    dependencies=[Depends(require_admin)],
)


@router.get("/admin/products", response_model=AdminProductListResponse)
def list_admin_products(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    q: str | None = Query(default=None, max_length=255),
    active: bool | None = Query(default=None),
    product_type: ProductType | None = Query(default=None),
    print_mode: PrintMode | None = Query(default=None),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> AdminProductListResponse:
    return admin_product_service.list_admin_products(
        db,
        limit=limit,
        offset=offset,
        q=q,
        active=active,
        product_type=product_type,
        print_mode=print_mode,
    )


@router.get("/admin/products/{product_id}", response_model=ProductResponse)
def get_admin_product(
    product_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> ProductResponse:
    return admin_product_service.get_admin_product(db, product_id=product_id)


@router.post(
    "/admin/products",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_product(
    payload: ProductCreate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> ProductResponse:
    return admin_product_service.create_product(db, payload=payload)


@router.patch("/admin/products/{product_id}", response_model=ProductResponse)
def update_product(
    product_id: uuid.UUID,
    payload: ProductUpdate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> ProductResponse:
    return admin_product_service.update_product(
        db, product_id=product_id, payload=payload
    )


@router.delete(
    "/admin/products/{product_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def deactivate_product(
    product_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> Response:
    admin_product_service.deactivate_product(db, product_id=product_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/admin/products/{product_id}/variants",
    response_model=ProductVariantResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_variant(
    product_id: uuid.UUID,
    payload: ProductVariantCreate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> ProductVariantResponse:
    return admin_product_service.create_variant(
        db, product_id=product_id, payload=payload
    )


@router.patch(
    "/admin/products/{product_id}/variants/{variant_id}",
    response_model=ProductVariantResponse,
)
def update_product_variant(
    product_id: uuid.UUID,
    variant_id: uuid.UUID,
    payload: ProductVariantUpdate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> ProductVariantResponse:
    return admin_product_service.update_variant(
        db,
        product_id=product_id,
        variant_id=variant_id,
        payload=payload,
    )


# Alias mantido por compatibilidade com clientes/testes anteriores.
@router.patch("/admin/variants/{variant_id}", response_model=ProductVariantResponse)
def update_variant_legacy(
    variant_id: uuid.UUID,
    payload: ProductVariantUpdate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> ProductVariantResponse:
    return admin_product_service.update_variant(
        db, variant_id=variant_id, payload=payload
    )


@router.delete(
    "/admin/variants/{variant_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_variant_legacy(
    variant_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> Response:
    admin_product_service.delete_variant(db, variant_id=variant_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/admin/products/{product_id}/images",
    response_model=ProductImageResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_product_image(
    product_id: uuid.UUID,
    file: UploadFile = File(...),
    alt_text: str | None = Form(default=None, max_length=255),
    position: int = Form(default=0, ge=0),
    is_primary: bool = Form(default=False),
    variant_id: uuid.UUID | None = Form(default=None),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> ProductImageResponse:
    return await admin_product_service.upload_product_image(
        db,
        product_id=product_id,
        file=file,
        storage=storage,
        alt_text=alt_text,
        position=position,
        is_primary=is_primary,
        variant_id=variant_id,
    )


@router.get("/admin/products/{product_id}/images/{image_id}")
def preview_admin_product_image(
    product_id: uuid.UUID,
    image_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Response:
    data, content_type = admin_product_service.read_product_image_bytes(
        db,
        product_id=product_id,
        image_id=image_id,
        storage=storage,
        require_active_product=False,
    )
    return Response(
        content=data,
        media_type=content_type,
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete(
    "/admin/products/{product_id}/images/{image_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_product_image(
    product_id: uuid.UUID,
    image_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Response:
    admin_product_service.delete_product_image(
        db,
        product_id=product_id,
        image_id=image_id,
        storage=storage,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
