"""Regras de negócio de pagamento, checkout e webhooks idempotentes (Etapa 4A)."""

from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.order import FulfillmentStatus, Order, PaymentStatus
from app.models.product import ProductVariant
from app.models.user import User
from app.schemas.payment import CheckoutResponseSchema, WebhookAckResponse
from app.services.payment import (
    PaymentError,
    PaymentEvent,
    PaymentProvider,
    WebhookPayloadError,
    WebhookSignatureError,
    get_payment_provider,
)

REFUND_RESTOCK_FULFILLMENT_STATUSES = frozenset(
    {
        FulfillmentStatus.PENDING_PAYMENT,
        FulfillmentStatus.PAID_IN_PRODUCTION,
        FulfillmentStatus.READY_TO_SHIP,
    }
)


def _error(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **extra},
    )


def create_order_checkout(
    db: Session,
    *,
    user: User,
    order_id: uuid.UUID,
    payment_provider: PaymentProvider,
) -> CheckoutResponseSchema:
    try:
        order = db.scalar(
            select(Order)
            .where(Order.id == order_id, Order.user_id == user.id)
            .with_for_update()
        )
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found",
            )
        if order.payment_status != PaymentStatus.PENDING:
            raise _error(
                status.HTTP_409_CONFLICT,
                "order_not_payable",
                "Order is not pending payment",
                payment_status=order.payment_status.value,
            )

        checkout = payment_provider.create_checkout(order)
        order.payment_provider = checkout.provider
        order.external_payment_id = checkout.external_payment_id
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except PaymentError as exc:
        db.rollback()
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "payment_provider_unavailable",
            "Payment provider temporarily unavailable",
        ) from exc
    except Exception:
        db.rollback()
        raise

    return CheckoutResponseSchema(
        order_id=order.id,
        provider=checkout.provider,
        external_payment_id=checkout.external_payment_id,
        checkout_url=checkout.checkout_url,
        pix_qr_code=checkout.pix_qr_code,
    )


def _restore_order_stock(db: Session, order: Order) -> None:
    qty_by_variant: dict[uuid.UUID, int] = defaultdict(int)
    for item in order.items:
        qty_by_variant[item.variant_id] += item.quantity

    variant_ids = sorted(qty_by_variant.keys())
    if not variant_ids:
        return

    variants = db.scalars(
        select(ProductVariant)
        .where(ProductVariant.id.in_(variant_ids))
        .order_by(ProductVariant.id)
        .with_for_update()
    ).all()
    for variant in variants:
        if variant.stock_qty is not None:
            variant.stock_qty += qty_by_variant[variant.id]


def process_payment_event(
    db: Session,
    *,
    provider_name: str,
    event: PaymentEvent,
) -> WebhookAckResponse:
    try:
        order = db.scalar(
            select(Order)
            .where(
                Order.payment_provider == provider_name,
                Order.external_payment_id == event.external_payment_id,
            )
            .options(selectinload(Order.items))
            .with_for_update()
        )
        if order is None:
            raise _error(
                status.HTTP_404_NOT_FOUND,
                "order_not_found",
                "Order not found for payment provider and external_payment_id",
            )

        # Idempotência: evento repetido para o estado atual não reprocessa.
        if order.payment_status == event.status:
            db.commit()
            return WebhookAckResponse(
                status="ignored",
                reason="already_processed",
                order_id=order.id,
                payment_status=order.payment_status,
                fulfillment_status=order.fulfillment_status,
            )

        current = order.payment_status
        target = event.status

        if current == PaymentStatus.PENDING and target == PaymentStatus.PAID:
            order.payment_status = PaymentStatus.PAID
            order.paid_at = event.paid_at or datetime.now(timezone.utc)
            if order.fulfillment_status == FulfillmentStatus.PENDING_PAYMENT:
                order.fulfillment_status = FulfillmentStatus.PAID_IN_PRODUCTION
        elif current == PaymentStatus.PENDING and target == PaymentStatus.FAILED:
            order.payment_status = PaymentStatus.FAILED
            _restore_order_stock(db, order)
        elif current == PaymentStatus.PAID and target == PaymentStatus.REFUNDED:
            order.payment_status = PaymentStatus.REFUNDED
            if order.fulfillment_status in REFUND_RESTOCK_FULFILLMENT_STATUSES:
                _restore_order_stock(db, order)
        else:
            # Transição regressiva ou inválida (ex.: PAID->FAILED, FAILED->PAID):
            # ignora com 200 OK para evitar retries infinitos sem duplicar efeitos.
            db.commit()
            return WebhookAckResponse(
                status="ignored",
                reason="invalid_transition",
                order_id=order.id,
                payment_status=order.payment_status,
                fulfillment_status=order.fulfillment_status,
            )

        db.commit()
        return WebhookAckResponse(
            status="processed",
            reason=None,
            order_id=order.id,
            payment_status=order.payment_status,
            fulfillment_status=order.fulfillment_status,
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def handle_payment_webhook(
    db: Session,
    *,
    provider_name: str,
    raw_body: bytes,
    headers: Mapping[str, str],
) -> WebhookAckResponse:
    normalized_provider = provider_name.strip().lower()
    try:
        provider = get_payment_provider(normalized_provider)
    except PaymentError as exc:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "unknown_payment_provider",
            "Unknown payment provider",
        ) from exc

    try:
        event = provider.verify_and_parse_webhook(raw_body, headers)
    except WebhookSignatureError as exc:
        raise _error(
            status.HTTP_401_UNAUTHORIZED,
            "invalid_webhook_signature",
            str(exc),
        ) from exc
    except WebhookPayloadError as exc:
        raise _error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "invalid_webhook_payload",
            str(exc),
        ) from exc

    return process_payment_event(db, provider_name=normalized_provider, event=event)


def approve_mock_payment(
    db: Session,
    *,
    order_id: uuid.UUID,
    target_status: PaymentStatus = PaymentStatus.PAID,
) -> WebhookAckResponse:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found",
        )
    if not order.external_payment_id:
        raise _error(
            status.HTTP_409_CONFLICT,
            "checkout_not_initialized",
            "Order checkout must be created before simulating payment",
        )

    event = PaymentEvent(
        provider="mock",
        external_payment_id=order.external_payment_id,
        status=target_status,
        event_id=f"dev_mock_{uuid.uuid4().hex}",
        paid_at=datetime.now(timezone.utc) if target_status == PaymentStatus.PAID else None,
        raw_status=target_status.value,
    )
    return process_payment_event(db, provider_name="mock", event=event)
