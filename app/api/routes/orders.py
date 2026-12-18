import uuid

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import require_customer
from app.db.session import get_db
from app.models.order import Order
from app.models.user import User
from app.schemas.order import OrderCreate, OrderListResponse, OrderResponse
from app.schemas.payment import CheckoutResponseSchema
from app.services import order_service, payment_service
from app.services.payment import PaymentProvider, get_payment_provider_dep
from app.services.shipping import ShippingProvider, get_shipping_provider_dep
from app.services.storage_service import StorageAdapter, get_storage_adapter_dep

router = APIRouter(prefix="/orders", tags=["orders"])


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def create_order(
    payload: OrderCreate,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_customer),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
    shipping_provider: ShippingProvider = Depends(get_shipping_provider_dep),
) -> Order:
    order, replayed = order_service.create_order_with_idempotency(
        db,
        user=current_user,
        payload=payload,
        storage=storage,
        shipping_provider=shipping_provider,
        idempotency_key=idempotency_key,
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
        response.headers["Idempotency-Replayed"] = "true"
    return order


@router.post("/{order_id}/checkout", response_model=CheckoutResponseSchema)
def checkout_order(
    order_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_customer),
    payment_provider: PaymentProvider = Depends(get_payment_provider_dep),
) -> CheckoutResponseSchema:
    return payment_service.create_order_checkout(
        db,
        user=current_user,
        order_id=order_id,
        payment_provider=payment_provider,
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


@router.delete("/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
def cancel_draft_order(
    order_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_customer),
) -> Response:
    order_service.cancel_draft_order(db, user=current_user, order_id=order_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
