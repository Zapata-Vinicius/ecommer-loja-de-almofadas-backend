import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import require_customer
from app.db.session import get_db
from app.models.order import Order
from app.models.user import User
from app.schemas.order import OrderCreate, OrderListResponse, OrderResponse
from app.services import order_service
from app.services.storage_service import StorageAdapter, get_storage_adapter_dep

router = APIRouter(prefix="/orders", tags=["orders"])


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def create_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_customer),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Order:
    return order_service.create_order(
        db, user=current_user, payload=payload, storage=storage
    )


@router.get("", response_model=OrderListResponse)
def list_orders(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_customer),
) -> OrderListResponse:
    return order_service.list_orders(db, user=current_user, limit=limit, offset=offset)


@router.get("/{order_id}", response_model=OrderResponse)
def get_order(
    order_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_customer),
) -> Order:
    return order_service.get_order_for_user(db, user=current_user, order_id=order_id)
