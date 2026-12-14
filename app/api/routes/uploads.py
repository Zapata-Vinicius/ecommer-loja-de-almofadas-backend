import uuid

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import require_customer
from app.db.session import get_db
from app.models.user import User
from app.schemas.upload import PrintUploadResponse
from app.services.storage_service import StorageAdapter, get_storage_adapter_dep
from app.services.upload_service import upload_custom_print

router = APIRouter(prefix="/uploads", tags=["uploads"])


@router.post(
    "/prints",
    response_model=PrintUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_print_upload(
    file: UploadFile = File(...),
    product_id: uuid.UUID = Form(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_customer),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> PrintUploadResponse:
    return await upload_custom_print(
        db=db,
        user=current_user,
        product_id=product_id,
        file=file,
        storage=storage,
    )
