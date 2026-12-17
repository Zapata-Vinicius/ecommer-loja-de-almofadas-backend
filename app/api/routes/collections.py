import uuid

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy.orm import Session

from app.api.routes.products import _etag_matches, redirect_catalog_media
from app.db.session import get_db
from app.schemas.collection import (
    PublicCollectionDetailResponse,
    PublicHomeCollectionResponse,
)
from app.services import collection_service
from app.services.storage_service import StorageAdapter, get_storage_adapter_dep

router = APIRouter(tags=["collections"])


@router.get("/home/collections", response_model=list[PublicHomeCollectionResponse])
def list_home_collections(
    db: Session = Depends(get_db),
) -> list[PublicHomeCollectionResponse]:
    return collection_service.list_public_home_collections(db)


@router.get("/collections/{slug}", response_model=PublicCollectionDetailResponse)
def get_public_collection_by_slug(
    slug: str,
    db: Session = Depends(get_db),
) -> PublicCollectionDetailResponse:
    return collection_service.get_public_collection_by_slug(db, slug=slug)


@router.get("/collections/{collection_id}/media/{media_id}")
def get_public_collection_media(
    collection_id: uuid.UUID,
    media_id: uuid.UUID,
    if_none_match: str | None = Header(default=None),
    db: Session = Depends(get_db),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Response:
    media, validated_key = collection_service.resolve_collection_media(
        db,
        collection_id=collection_id,
        media_id=media_id,
        require_public_visibility=True,
    )
    if redirect := redirect_catalog_media(validated_key):
        return redirect
    etag = f'"{media.id}"'
    if _etag_matches(if_none_match, etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={
                "Cache-Control": "public, no-cache",
                "ETag": etag,
            },
        )

    data = collection_service.read_collection_media_storage(
        storage,
        file_key=validated_key,
    )
    return Response(
        content=data,
        media_type=media.mime_type,
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "public, no-cache",
            "ETag": etag,
            "X-Content-Type-Options": "nosniff",
        },
    )
