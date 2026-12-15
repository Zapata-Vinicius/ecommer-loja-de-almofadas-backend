from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.db.session import get_db
from app.schemas.payment import WebhookAckResponse
from app.services import payment_service

router = APIRouter(prefix="/webhooks/payments", tags=["webhooks"])


@router.post("/{provider}", response_model=WebhookAckResponse)
async def receive_payment_webhook(
    provider: str,
    request: Request,
    db: Session = Depends(get_db),
) -> WebhookAckResponse:
    raw_body = await request.body()
    return await run_in_threadpool(
        payment_service.handle_payment_webhook,
        db,
        provider_name=provider,
        raw_body=raw_body,
        headers=request.headers,
    )
