"""Regras de negócio de pagamento, checkout e webhooks idempotentes (Etapa 4A)."""

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
import logging
from typing import Any
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models.idempotency_key import IdempotencyKey, WEBHOOK_IDEMPOTENCY_PREFIX
from app.models.order import FulfillmentStatus, Order, PaymentStatus
from app.models.user import User
from app.schemas.payment import (
    CheckoutResponseSchema,
    MercadoPagoPreferenceResponse,
    MercadoPagoWebhookResponse,
    WebhookAckResponse,
)
from app.services import email_service
from app.services.email import EmailProvider
from app.services.order_service import reserve_order_stock, restore_order_stock
from app.services.payment import (
    MercadoPagoPaymentProvider,
    PaymentError,
    PaymentEvent,
    PaymentProvider,
    WebhookPayloadError,
    WebhookSignatureError,
    get_mercadopago_provider,
    get_payment_provider,
)
from app.services.payment.mercadopago import (
    MercadoPagoPaymentDetails,
    MercadoPagoPaymentNotFound,
    MercadoPagoUnavailable,
)

logger = logging.getLogger(__name__)

MP_PENDING_STATUSES = frozenset({"pending", "in_process", "authorized"})
MP_RETRYABLE_STATUSES = MP_PENDING_STATUSES | {"rejected"}
MP_REFUNDED_STATUSES = frozenset({"refunded", "charged_back"})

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
    if isinstance(payment_provider, MercadoPagoPaymentProvider):
        preference = create_mercadopago_preference(
            db, user=user, order_id=order_id, mp_provider=payment_provider
        )
        return CheckoutResponseSchema(
            order_id=order_id,
            provider=payment_provider.provider_name,
            external_payment_id=preference.preference_id,
            checkout_url=preference.checkout_url,
            pix_qr_code=None,
        )

    try:
        order = db.scalar(
            select(Order)
            .where(Order.id == order_id, Order.user_id == user.id)
            .options(selectinload(Order.items))
            .with_for_update()
        )
        order = _payable_order(order)
        _check_payment_provider(order, payment_provider.provider_name)
        reserve_order_stock(db, order)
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


def process_payment_event(
    db: Session,
    *,
    provider_name: str,
    event: PaymentEvent,
    email_provider: EmailProvider | None = None,
) -> WebhookAckResponse:
    email_job: email_service.PendingEmailJob | None = None
    try:
        order = db.scalar(
            select(Order)
            .where(
                Order.payment_provider == provider_name,
                Order.external_payment_id == event.external_payment_id,
            )
            .options(selectinload(Order.items), selectinload(Order.user))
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
        email_provider_name = email_provider.provider_name if email_provider is not None else None

        if current == PaymentStatus.PENDING and target == PaymentStatus.PAID:
            _record_approved_payment(db, order, event.paid_at)
            email_job = email_service.enqueue_order_paid_email(
                db, order=order, provider_name=email_provider_name
            )
        elif current == PaymentStatus.PENDING and target == PaymentStatus.FAILED:
            order.payment_status = PaymentStatus.FAILED
            restore_order_stock(db, order)
        elif current == PaymentStatus.PAID and target == PaymentStatus.REFUNDED:
            order.payment_status = PaymentStatus.REFUNDED
            if order.fulfillment_status in REFUND_RESTOCK_FULFILLMENT_STATUSES:
                restore_order_stock(db, order)
            email_job = email_service.enqueue_order_refunded_email(
                db, order=order, provider_name=email_provider_name
            )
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

        ack = WebhookAckResponse(
            status="processed",
            reason=None,
            order_id=order.id,
            payment_status=order.payment_status,
            fulfillment_status=order.fulfillment_status,
        )
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise

    email_service.dispatch_email_job(email_job, provider=email_provider)
    return ack


def handle_payment_webhook(
    db: Session,
    *,
    provider_name: str,
    raw_body: bytes,
    headers: Mapping[str, str],
    email_provider: EmailProvider | None = None,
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

    return process_payment_event(
        db,
        provider_name=normalized_provider,
        event=event,
        email_provider=email_provider,
    )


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


def _payable_order(order: Order | None) -> Order:
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    if order.payment_status != PaymentStatus.PENDING:
        raise _error(
            status.HTTP_409_CONFLICT,
            "order_not_payable",
            "Order is not pending payment",
            payment_status=order.payment_status.value,
        )
    return order


def _check_payment_provider(order: Order, provider_name: str) -> None:
    if order.payment_provider is not None and order.payment_provider != provider_name:
        raise _error(
            status.HTTP_409_CONFLICT,
            "payment_provider_conflict",
            "Order already has a checkout with another provider",
        )


def _record_approved_payment(
    db: Session, order: Order, paid_at: datetime | None
) -> None:
    # A preference issued by an older deployment can still be paid.
    try:
        reserve_order_stock(db, order)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_409_CONFLICT:
            raise
        logger.error(
            "Approved payment has insufficient stock",
            extra={"order_id": str(order.id), "stock_conflict": exc.detail},
        )
        order.fulfillment_status = FulfillmentStatus.ERROR
    else:
        if order.fulfillment_status == FulfillmentStatus.PENDING_PAYMENT:
            order.fulfillment_status = FulfillmentStatus.PAID_IN_PRODUCTION

    order.payment_status = PaymentStatus.PAID
    order.paid_at = paid_at or datetime.now(timezone.utc)


def _saved_preference(
    order: Order, provider: MercadoPagoPaymentProvider
) -> MercadoPagoPreferenceResponse | None:
    if not order.mp_preference_id or not order.mp_checkout_url:
        return None
    return MercadoPagoPreferenceResponse(
        order_id=order.id,
        preference_id=order.mp_preference_id,
        checkout_url=order.mp_checkout_url,
        environment=provider.environment,
    )


def create_mercadopago_preference(
    db: Session,
    *,
    user: User,
    order_id: uuid.UUID,
    mp_provider: MercadoPagoPaymentProvider | None = None,
    return_frontend_url: str | None = None,
) -> MercadoPagoPreferenceResponse:
    provider = mp_provider or get_mercadopago_provider()
    try:
        owned_order = (
            select(Order)
            .where(Order.id == order_id, Order.user_id == user.id)
            .options(selectinload(Order.items))
            .with_for_update()
        )
        order = _payable_order(db.scalar(owned_order))
        _check_payment_provider(order, provider.provider_name)
        saved = _saved_preference(order, provider)
        if saved is not None:
            reserve_order_stock(db, order)
            db.commit()
            return saved

        # Keep the loaded snapshots for the provider and release the database connection.
        preference_id = order.mp_preference_id
        if not preference_id and order.payment_provider == provider.provider_name:
            preference_id = order.external_payment_id
        db.expunge(order)
        db.rollback()

        preference = (
            provider.fetch_preference(preference_id, order)
            if preference_id
            else provider.create_preference(order, frontend_url=return_frontend_url)
        )

        order = _payable_order(db.scalar(owned_order))
        _check_payment_provider(order, provider.provider_name)
        reserve_order_stock(db, order)
        saved = _saved_preference(order, provider)
        if saved is None:
            order.payment_provider = provider.provider_name
            order.mp_preference_id = preference.preference_id
            order.mp_checkout_url = preference.checkout_url
            order.external_payment_id = preference.preference_id
            saved = MercadoPagoPreferenceResponse(
                order_id=order.id,
                preference_id=preference.preference_id,
                checkout_url=preference.checkout_url,
                environment=preference.environment,
            )
        db.commit()
        return saved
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


def _extract_mp_notification_info(
    raw_body: bytes,
    query_params: Mapping[str, str],
) -> tuple[str, str | None]:
    try:
        parsed = json.loads(raw_body) if raw_body else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = None
    body = parsed if isinstance(parsed, dict) else {}
    body_data = body.get("data")
    body_id = body_data.get("id") if isinstance(body_data, dict) else None
    notification_type = query_params.get("type") or body.get("type") or ""
    return str(notification_type).strip().lower(), str(body_id) if body_id is not None else None


def _mercadopago_event_key(
    db: Session, *, user_id: uuid.UUID, key: str
) -> IdempotencyKey | None:
    return db.scalar(
        select(IdempotencyKey).where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
    )


def _mp_ack(order: Order, *, reason: str | None = None) -> MercadoPagoWebhookResponse:
    return MercadoPagoWebhookResponse(
        status="ignored" if reason else "processed",
        reason=reason,
        order_id=order.id,
        payment_status=order.payment_status,
        fulfillment_status=order.fulfillment_status,
    )


def handle_mercadopago_webhook(
    db: Session,
    *,
    raw_body: bytes,
    headers: Mapping[str, str],
    query_params: Mapping[str, str],
    mp_provider: MercadoPagoPaymentProvider | None = None,
    email_provider: EmailProvider | None = None,
) -> MercadoPagoWebhookResponse:
    provider = mp_provider or get_mercadopago_provider()
    payment_id = query_params.get("data.id")
    try:
        provider.verify_webhook_signature(headers, data_id=payment_id)
    except WebhookSignatureError as exc:
        raise _error(
            status.HTTP_401_UNAUTHORIZED, "invalid_webhook_signature", str(exc)
        ) from exc

    notification_type, body_id = _extract_mp_notification_info(raw_body, query_params)
    if payment_id is not None and body_id is not None and body_id != payment_id:
        raise _error(status.HTTP_400_BAD_REQUEST, "webhook_id_mismatch", "Webhook resource IDs disagree")
    if notification_type != "payment":
        return MercadoPagoWebhookResponse(status="ignored", reason="non_payment_notification")
    if not payment_id or len(payment_id) > 40 or not payment_id.isascii() or not payment_id.isdecimal():
        raise _error(status.HTTP_400_BAD_REQUEST, "invalid_payment_id", "A signed payment ID is required")

    try:
        payment = provider.fetch_payment(payment_id)
    except MercadoPagoPaymentNotFound:
        logger.info("Mercado Pago payment not found", extra={"mp_payment_id": payment_id})
        return MercadoPagoWebhookResponse(status="ignored", reason="ignored_payment_not_found")
    except MercadoPagoUnavailable as exc:
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "payment_provider_unavailable",
            "Failed to query payment details from Mercado Pago",
        ) from exc
    except PaymentError as exc:
        raise _error(
            status.HTTP_502_BAD_GATEWAY,
            "payment_provider_error",
            "Invalid payment details from Mercado Pago",
        ) from exc

    if not payment.external_reference:
        return MercadoPagoWebhookResponse(status="ignored", reason="missing_external_reference")
    try:
        order_id = uuid.UUID(payment.external_reference)
        if str(order_id) != payment.external_reference:
            raise ValueError("Expected canonical order UUID")
    except ValueError:
        logger.warning("Mercado Pago payment has invalid order reference", extra={"mp_payment_id": payment_id})
        return MercadoPagoWebhookResponse(status="ignored", reason="invalid_external_reference")

    mp_status = payment.status
    if mp_status not in MP_RETRYABLE_STATUSES | MP_REFUNDED_STATUSES | {"approved", "cancelled"}:
        logger.warning("Unsupported Mercado Pago payment status", extra={"mp_payment_id": payment_id})
        return MercadoPagoWebhookResponse(status="ignored", reason="unsupported_status")

    key = f"{WEBHOOK_IDEMPOTENCY_PREFIX}mercadopago:{payment_id}:{mp_status}"
    request_hash = hashlib.sha256(
        f"mercadopago:{payment_id}:{mp_status}:{payment.amount_cents}".encode("utf-8")
    ).hexdigest()
    event_user_id = None
    email_job: email_service.PendingEmailJob | None = None
    try:
        order = db.scalar(
            select(Order)
            .where(Order.id == order_id)
            .options(selectinload(Order.items), selectinload(Order.user))
            .with_for_update()
        )
        if order is None:
            db.rollback()
            return MercadoPagoWebhookResponse(status="ignored", reason="order_not_found")
        if not order.mp_preference_id or order.payment_provider != provider.provider_name:
            ack = _mp_ack(order, reason="mercadopago_preference_missing")
            db.rollback()
            return ack
        if payment.currency_id != "BRL" or payment.amount_cents != order.total_cents:
            reason = "currency_mismatch" if payment.currency_id != "BRL" else "amount_mismatch"
            logger.error(
                "Mercado Pago %s", reason.replace("_", " "),
                extra={
                    "order_id": str(order_id),
                    "mp_payment_id": payment_id,
                    "expected_cents": order.total_cents,
                    "received_cents": payment.amount_cents,
                },
            )
            ack = _mp_ack(order, reason=reason)
            db.rollback()
            return ack

        event_user_id = order.user_id
        existing_key = _mercadopago_event_key(db, user_id=event_user_id, key=key)
        if existing_key is not None:
            if existing_key.order_id != order_id or existing_key.request_hash != request_hash:
                raise _error(
                    status.HTTP_409_CONFLICT, "webhook_idempotency_conflict",
                    "Payment event conflicts with an existing record",
                )
            ack = _mp_ack(order, reason="already_processed")
            db.rollback()
            return ack

        previous_status = order.payment_status
        reason = _apply_mercadopago_status(db, order, payment)
        email_provider_name = email_provider.provider_name if email_provider is not None else None
        if reason is None:
            if (
                previous_status != PaymentStatus.PAID
                and order.payment_status == PaymentStatus.PAID
            ):
                email_job = email_service.enqueue_order_paid_email(
                    db, order=order, provider_name=email_provider_name
                )
            elif (
                previous_status != PaymentStatus.REFUNDED
                and order.payment_status == PaymentStatus.REFUNDED
            ):
                email_job = email_service.enqueue_order_refunded_email(
                    db, order=order, provider_name=email_provider_name,
                    refunded_at=payment.updated_at,
                )
        db.add(IdempotencyKey(user_id=event_user_id, key=key, request_hash=request_hash, order_id=order_id))
        ack = _mp_ack(order, reason=reason)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if event_user_id is not None and constraint == "uq_idempotency_keys_user_key":
            existing_key = _mercadopago_event_key(db, user_id=event_user_id, key=key)
            is_duplicate = (
                existing_key is not None
                and existing_key.order_id == order_id
                and existing_key.request_hash == request_hash
            )
            db.rollback()
            if is_duplicate:
                return MercadoPagoWebhookResponse(
                    status="ignored", reason="already_processed", order_id=order_id
                )
        raise
    except Exception:
        db.rollback()
        raise

    # Envio HTTP sempre fora da transação do PostgreSQL; falha nunca derruba o webhook.
    email_service.dispatch_email_job(email_job, provider=email_provider)
    return ack


def _apply_mercadopago_status(
    db: Session, order: Order, payment: MercadoPagoPaymentDetails
) -> str | None:
    current = order.payment_status
    if payment.status == "approved":
        if current in (PaymentStatus.PENDING, PaymentStatus.FAILED) and order.mp_payment_id is None:
            # A different payment attempt can succeed after an earlier attempt was cancelled.
            _record_approved_payment(db, order, payment.paid_at)
            order.mp_payment_id = payment.payment_id
            order.external_payment_id = payment.payment_id
            return None
        if order.mp_payment_id == payment.payment_id:
            return "already_processed"
        duplicate = order.mp_payment_id is not None
        logger.critical(
            "Mercado Pago %s order_id=%s payment_id=%s winning_payment_id=%s",
            "duplicate payment approval" if duplicate else "approval for closed order",
            order.id,
            payment.payment_id,
            order.mp_payment_id,
            extra={
                "order_id": str(order.id),
                "mp_payment_id": payment.payment_id,
                "winning_payment_id": order.mp_payment_id,
            },
        )
        return "duplicate_payment_alert" if duplicate else "late_payment_alert"

    if payment.status in MP_REFUNDED_STATUSES:
        if payment.payment_id != order.mp_payment_id:
            logger.warning(
                "Ignoring Mercado Pago refund for a different payment",
                extra={
                    "order_id": str(order.id),
                    "mp_payment_id": payment.payment_id,
                    "winning_payment_id": order.mp_payment_id,
                },
            )
            return "refund_payment_mismatch"
        if current == PaymentStatus.PAID:
            order.payment_status = PaymentStatus.REFUNDED
            if order.fulfillment_status in REFUND_RESTOCK_FULFILLMENT_STATUSES:
                restore_order_stock(db, order)
            return None
        if current == PaymentStatus.REFUNDED:
            return "already_processed"
        return "invalid_transition"

    if payment.status == "cancelled" and current == PaymentStatus.PENDING:
        order.payment_status = PaymentStatus.FAILED
        restore_order_stock(db, order)
        return None

    # A rejection ends the attempt but leaves the order payable and stock reserved.
    if payment.status in MP_RETRYABLE_STATUSES and current == PaymentStatus.PENDING:
        return None
    return "invalid_transition"
