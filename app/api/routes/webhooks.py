from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.db.session import get_db
from app.schemas.payment import MercadoPagoWebhookResponse, WebhookAckResponse
from app.services import payment_service
from app.services.email import EmailProvider, get_email_provider_dep
from app.services.payment import (
    MercadoPagoPaymentProvider,
    get_mercadopago_provider_dep,
)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/payments/{provider}", response_model=WebhookAckResponse)
async def receive_payment_webhook(
    provider: str,
    request: Request,
    db: Session = Depends(get_db),
    email_provider: EmailProvider = Depends(get_email_provider_dep),
) -> WebhookAckResponse:
    raw_body = await request.body()
    return await run_in_threadpool(
        payment_service.handle_payment_webhook,
        db,
        provider_name=provider,
        raw_body=raw_body,
        headers=request.headers,
        email_provider=email_provider,
    )


@router.post("/mercadopago", response_model=MercadoPagoWebhookResponse)
async def receive_mercadopago_webhook(
    request: Request,
    db: Session = Depends(get_db),
    mp_provider: MercadoPagoPaymentProvider = Depends(get_mercadopago_provider_dep),
    email_provider: EmailProvider = Depends(get_email_provider_dep),
) -> MercadoPagoWebhookResponse:
    raw_body = await request.body()
    return await run_in_threadpool(
        payment_service.handle_mercadopago_webhook,
        db,
        raw_body=raw_body,
        headers=request.headers,
        query_params=request.query_params,
        mp_provider=mp_provider,
        email_provider=email_provider,
    )
