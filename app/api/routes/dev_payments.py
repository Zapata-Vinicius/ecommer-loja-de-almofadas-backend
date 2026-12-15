import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.schemas.payment import MockPaymentApproveRequest, WebhookAckResponse
from app.services import payment_service

router = APIRouter(prefix="/dev/mock-payments", tags=["dev"])


@router.post("/{order_id}/approve", response_model=WebhookAckResponse)
def approve_mock_payment(
    order_id: uuid.UUID,
    payload: MockPaymentApproveRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> WebhookAckResponse:
    # Guarda redundante (defesa em profundidade além da montagem condicional em main.py).
    if settings.payment_provider != "mock" or settings.is_production:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    target_status = payload.status if payload is not None else MockPaymentApproveRequest().status
    return payment_service.approve_mock_payment(
        db, order_id=order_id, target_status=target_status
    )
