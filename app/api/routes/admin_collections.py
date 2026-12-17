import asyncio
import uuid

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.db.session import get_db
from app.models.user import User
from app.schemas.collection import (
    INT4_MAX,
    AdminCollectionDetailResponse,
    AdminCollectionListItemResponse,
    CollectionCreate,
    CollectionMediaResponse,
    CollectionMediaUpdate,
    CollectionProductsUpdate,
    CollectionUpdate,
)
from app.services import collection_service
from app.services.storage_service import StorageAdapter, get_storage_adapter_dep

router = APIRouter(
    tags=["admin-collections"],
    dependencies=[Depends(require_admin)],
)


@router.get("/admin/collections", response_model=list[AdminCollectionListItemResponse])
def list_admin_collections(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> list[AdminCollectionListItemResponse]:
    return collection_service.list_admin_collections(db)


@router.get(
    "/admin/collections/{collection_id}",
    response_model=AdminCollectionDetailResponse,
)
def get_admin_collection(
    collection_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> AdminCollectionDetailResponse:
    return collection_service.get_admin_collection(db, collection_id=collection_id)


@router.post(
    "/admin/collections",
    response_model=AdminCollectionDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_collection(
    payload: CollectionCreate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> AdminCollectionDetailResponse:
    return collection_service.create_collection(db, payload=payload)


@router.patch(
    "/admin/collections/{collection_id}",
    response_model=AdminCollectionDetailResponse,
)
def update_collection(
    collection_id: uuid.UUID,
    payload: CollectionUpdate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> AdminCollectionDetailResponse:
    return collection_service.update_collection(
        db, collection_id=collection_id, payload=payload
    )


@router.delete(
    "/admin/collections/{collection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def deactivate_collection(
    collection_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> Response:
    collection_service.deactivate_collection(db, collection_id=collection_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/admin/collections/{collection_id}/products",
    response_model=AdminCollectionDetailResponse,
)
def replace_collection_products(
    collection_id: uuid.UUID,
    payload: CollectionProductsUpdate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> AdminCollectionDetailResponse:
    return collection_service.replace_collection_products(
        db, collection_id=collection_id, payload=payload
    )


@router.post(
    "/admin/collections/{collection_id}/media",
    response_model=CollectionMediaResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_collection_media(
    collection_id: uuid.UUID,
    file: UploadFile = File(...),
    alt_text: str | None = Form(default=None, max_length=200),
    position: int = Form(default=0, ge=0, le=INT4_MAX),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> CollectionMediaResponse:
    return await collection_service.upload_collection_media(
        db,
        collection_id=collection_id,
        file=file,
        storage=storage,
        alt_text=alt_text,
        position=position,
    )


@router.patch(
    "/admin/collections/{collection_id}/media/{media_id}",
    response_model=CollectionMediaResponse,
)
def update_collection_media(
    collection_id: uuid.UUID,
    media_id: uuid.UUID,
    payload: CollectionMediaUpdate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> CollectionMediaResponse:
    return collection_service.update_collection_media(
        db,
        collection_id=collection_id,
        media_id=media_id,
        payload=payload,
    )


@router.delete(
    "/admin/collections/{collection_id}/media/{media_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_collection_media(
    collection_id: uuid.UUID,
    media_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Response:
    await asyncio.to_thread(
        collection_service.delete_collection_media,
        db,
        collection_id=collection_id,
        media_id=media_id,
        storage=storage,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/admin/collections/{collection_id}/media/{media_id}")
def preview_admin_collection_media(
    collection_id: uuid.UUID,
    media_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Response:
    data, mime_type = collection_service.read_collection_media_bytes(
        db,
        collection_id=collection_id,
        media_id=media_id,
        storage=storage,
        require_public_visibility=False,
    )
    return Response(
        content=data,
        media_type=mime_type,
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
