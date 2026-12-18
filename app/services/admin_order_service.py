"""Regras de negócio do Painel Admin: pedidos, NF-e, etiquetas e downloads (Etapa 5A)."""

from datetime import UTC, datetime
from typing import Any
import uuid

from fastapi import HTTPException, status
from sqlalchemy import case, func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from app.models.email import RETRY_AFTER, EmailDelivery, EmailDeliveryStatus
from app.models.order import FulfillmentStatus, Order, OrderItem, PaymentStatus
from app.models.shipment_invoice import LabelStatus, NfeStatus, ShipmentAndInvoice
from app.models.user import User
from app.schemas.admin_order import (
    AdminEmailDeliveryResponse,
    AdminOrderDetailResponse,
    AdminOrderListResponse,
    AdminOrderSummaryResponse,
    AdminShipmentInvoiceResponse,
)
from app.services import email_service
from app.services.email import EmailProvider
from app.services.invoice import InvoiceError, InvoiceProvider
from app.services.shipping import ShippingError, ShippingProvider
from app.services.storage_service import (
    StorageAdapter,
    StorageError,
    StorageObjectNotFoundError,
    StoragePathError,
    validate_storage_key,
)
from app.services.upload_service import detect_image_format_by_magic_bytes

ALLOWED_FULFILLMENT_TRANSITIONS: dict[FulfillmentStatus, FulfillmentStatus] = {
    FulfillmentStatus.PAID_IN_PRODUCTION: FulfillmentStatus.READY_TO_SHIP,
    FulfillmentStatus.READY_TO_SHIP: FulfillmentStatus.SHIPPED,
    FulfillmentStatus.SHIPPED: FulfillmentStatus.DELIVERED,
}


def _error(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **extra},
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _check_fulfillment_hold(order: Order) -> None:
    if order.fulfillment_status == FulfillmentStatus.ERROR:
        raise _error(
            status.HTTP_409_CONFLICT,
            "order_fulfillment_on_hold",
            "Resolve the fulfillment issue before continuing",
        )


def list_admin_orders(
    db: Session,
    *,
    limit: int = 20,
    offset: int = 0,
    payment_status: PaymentStatus | None = None,
    fulfillment_status: FulfillmentStatus | None = None,
    q: str | None = None,
) -> AdminOrderListResponse:
    conditions = []
    if payment_status is not None:
        conditions.append(Order.payment_status == payment_status)
    else:
        conditions.append(
            or_(Order.payment_status != PaymentStatus.PENDING, Order.payment_provider.is_not(None))
        )
    if fulfillment_status is not None:
        conditions.append(Order.fulfillment_status == fulfillment_status)
    if q is not None and q.strip():
        query_text = q.strip()
        email_pattern = f"%{_escape_like(query_text)}%"
        try:
            parsed_uuid = uuid.UUID(query_text)
        except ValueError:
            conditions.append(User.email.ilike(email_pattern, escape="\\"))
        else:
            conditions.append(
                or_(
                    Order.id == parsed_uuid,
                    User.email.ilike(email_pattern, escape="\\"),
                )
            )

    count_stmt = select(func.count(Order.id)).select_from(Order).join(User, Order.user_id == User.id)
    if conditions:
        count_stmt = count_stmt.where(*conditions)
    total = int(db.scalar(count_stmt) or 0)

    orders_stmt = (
        select(Order)
        .join(User, Order.user_id == User.id)
        .options(
            selectinload(Order.user),
            selectinload(Order.items),
            selectinload(Order.shipment_and_invoice),
        )
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if conditions:
        orders_stmt = orders_stmt.where(*conditions)

    orders = db.scalars(orders_stmt).all()
    items = [
        AdminOrderSummaryResponse(
            id=order.id,
            customer_name=order.user.name,
            customer_email=order.user.email,
            payment_status=order.payment_status,
            fulfillment_status=order.fulfillment_status,
            total_cents=order.total_cents,
            item_count=sum(item.quantity for item in order.items),
            has_custom_items=any(item.custom_file_key is not None for item in order.items),
            nfe_status=(
                order.shipment_and_invoice.nfe_status
                if order.shipment_and_invoice is not None
                else None
            ),
            label_status=(
                order.shipment_and_invoice.label_status
                if order.shipment_and_invoice is not None
                else None
            ),
            tracking_code=(
                order.shipment_and_invoice.tracking_code
                if order.shipment_and_invoice is not None
                else None
            ),
            created_at=order.created_at,
        )
        for order in orders
    ]
    return AdminOrderListResponse(items=items, total=total, limit=limit, offset=offset)


def get_admin_order_detail(
    db: Session,
    *,
    order_id: uuid.UUID,
) -> AdminOrderDetailResponse:
    order = db.scalar(
        select(Order)
        .where(Order.id == order_id)
        .options(
            selectinload(Order.user),
            selectinload(Order.items),
            selectinload(Order.shipment_and_invoice),
            selectinload(Order.email_deliveries),
        )
    )
    if order is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "order_not_found",
            "Order not found",
        )
    return AdminOrderDetailResponse.from_order(order)


def issue_order_nfe(
    db: Session,
    *,
    order_id: uuid.UUID,
    invoice_provider: InvoiceProvider,
) -> AdminShipmentInvoiceResponse:
    try:
        order = db.scalar(
            select(Order)
            .where(Order.id == order_id)
            .options(
                selectinload(Order.user),
                selectinload(Order.items),
                selectinload(Order.shipment_and_invoice),
            )
            .with_for_update()
        )
        if order is None:
            raise _error(
                status.HTTP_404_NOT_FOUND,
                "order_not_found",
                "Order not found",
            )
        if order.payment_status != PaymentStatus.PAID:
            raise _error(
                status.HTTP_409_CONFLICT,
                "order_not_paid",
                "Order must be paid before issuing NF-e",
                payment_status=order.payment_status.value,
            )
        _check_fulfillment_hold(order)

        record = order.shipment_and_invoice
        if (
            record is not None
            and record.nfe_status == NfeStatus.AUTHORIZED
            and record.nfe_key
        ):
            db.commit()
            return AdminShipmentInvoiceResponse.from_model(record)

        if record is None:
            record = ShipmentAndInvoice(order_id=order.id)
            db.add(record)
            db.flush()

        try:
            result = invoice_provider.issue_nfe(order, list(order.items), order.user)
        except (InvoiceError, StorageError) as exc:
            record.nfe_status = NfeStatus.REJECTED
            record.last_error = str(exc) or "Invoice provider unavailable"
            db.commit()
            raise _error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "invoice_provider_unavailable",
                "Invoice provider temporarily unavailable",
            ) from exc

        if result.status != NfeStatus.AUTHORIZED or not result.nfe_key:
            record.bling_order_id = result.bling_order_id or record.bling_order_id
            record.nfe_status = NfeStatus.REJECTED
            record.last_error = result.error or "NF-e rejected by provider"
            db.commit()
            raise _error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "invoice_provider_unavailable",
                record.last_error,
            )

        record.bling_order_id = result.bling_order_id
        record.nfe_status = NfeStatus.AUTHORIZED
        record.nfe_key = result.nfe_key
        record.nfe_pdf_url = result.nfe_pdf_url
        record.last_error = None
        db.commit()
        db.refresh(record)
        return AdminShipmentInvoiceResponse.from_model(record)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def create_order_label(
    db: Session,
    *,
    order_id: uuid.UUID,
    shipping_provider: ShippingProvider,
) -> AdminShipmentInvoiceResponse:
    try:
        order = db.scalar(
            select(Order)
            .where(Order.id == order_id)
            .options(selectinload(Order.shipment_and_invoice))
            .with_for_update()
        )
        if order is None:
            raise _error(
                status.HTTP_404_NOT_FOUND,
                "order_not_found",
                "Order not found",
            )
        if order.payment_status != PaymentStatus.PAID:
            raise _error(
                status.HTTP_409_CONFLICT,
                "order_not_paid",
                "Order must be paid before creating shipping label",
                payment_status=order.payment_status.value,
            )
        _check_fulfillment_hold(order)

        record = order.shipment_and_invoice
        if (
            record is None
            or record.nfe_status != NfeStatus.AUTHORIZED
            or not record.nfe_key
        ):
            raise _error(
                status.HTTP_409_CONFLICT,
                "nfe_required_for_label",
                "Authorized NF-e is required before creating shipping label",
            )

        if record.manual_tracking_at is not None:
            raise _error(409, "manual_tracking_registered", "Manual tracking already registered")
        if record.label_status == LabelStatus.CREATED and record.tracking_code:
            db.commit()
            return AdminShipmentInvoiceResponse.from_model(record)

        try:
            label = shipping_provider.create_label(order, record.nfe_key)
        except (ShippingError, StorageError) as exc:
            record.label_status = LabelStatus.FAILED
            record.last_error = str(exc) or "Shipping provider unavailable"
            db.commit()
            raise _error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "shipping_provider_unavailable",
                "Shipping provider temporarily unavailable",
            ) from exc

        record.shipping_provider = label.provider
        record.tracking_code = label.tracking_code
        record.label_pdf_url = label.label_pdf_url
        record.label_status = LabelStatus.CREATED
        record.last_error = None
        db.commit()
        db.refresh(record)
        return AdminShipmentInvoiceResponse.from_model(record)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def update_order_fulfillment(
    db: Session,
    *,
    order_id: uuid.UUID,
    target_status: FulfillmentStatus,
    admin_id: uuid.UUID,
    tracking_code: str | None = None,
    tracking_carrier: str | None = None,
    email_provider: EmailProvider | None = None,
) -> AdminOrderDetailResponse:
    email_job: email_service.PendingEmailJob | None = None
    try:
        order = db.scalar(
            select(Order)
            .where(Order.id == order_id)
            .options(
                selectinload(Order.user),
                selectinload(Order.items),
                selectinload(Order.shipment_and_invoice),
                selectinload(Order.email_deliveries),
            )
            .with_for_update()
        )
        if order is None:
            raise _error(
                status.HTTP_404_NOT_FOUND,
                "order_not_found",
                "Order not found",
            )
        if order.payment_status != PaymentStatus.PAID:
            raise _error(
                status.HTTP_409_CONFLICT,
                "order_not_paid",
                "Order must be paid before updating fulfillment status",
                payment_status=order.payment_status.value,
            )

        expected_next = ALLOWED_FULFILLMENT_TRANSITIONS.get(order.fulfillment_status)
        if expected_next != target_status:
            raise _error(
                status.HTTP_409_CONFLICT,
                "invalid_fulfillment_transition",
                f"Cannot transition fulfillment from {order.fulfillment_status.value} to {target_status.value}",
                current_status=order.fulfillment_status.value,
                target_status=target_status.value,
            )

        if target_status == FulfillmentStatus.SHIPPED:
            record = order.shipment_and_invoice
            if tracking_code:
                if record is None:
                    record = ShipmentAndInvoice(order=order)
                    db.add(record)
                elif record.tracking_code or record.label_status == LabelStatus.CREATED:
                    raise _error(409, "tracking_already_registered", "Tracking already registered")
                record.tracking_code = tracking_code
                record.tracking_carrier = tracking_carrier
                record.manual_tracking_by = admin_id
                record.manual_tracking_at = func.now()
                record.shipping_provider = "manual"
            if record is None or not record.tracking_code:
                raise _error(
                    status.HTTP_409_CONFLICT,
                    "tracking_code_required",
                    "Tracking code is required before marking order as SHIPPED",
                )
            email_provider_name = (
                email_provider.provider_name if email_provider is not None else None
            )
            email_job = email_service.enqueue_order_shipped_email(
                db,
                order=order,
                tracking_code=record.tracking_code,
                tracking_carrier=record.tracking_carrier,
                provider_name=email_provider_name,
            )

        order.fulfillment_status = target_status
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise

    # Envio HTTP sempre fora da transação do PostgreSQL; falha nunca derruba a expedição.
    if email_job is not None:
        email_service.dispatch_email_job(email_job, provider=email_provider)

    db.expire_all()
    return get_admin_order_detail(db, order_id=order_id)


def retry_order_email_delivery(
    db: Session,
    *,
    order_id: uuid.UUID,
    delivery_id: uuid.UUID,
    email_provider: EmailProvider | None = None,
) -> AdminEmailDeliveryResponse:
    now = datetime.now(UTC)
    failed = EmailDelivery.status == EmailDeliveryStatus.FAILED
    stale = (
        (EmailDelivery.status == EmailDeliveryStatus.PENDING)
        & (EmailDelivery.last_attempt_at <= now - RETRY_AFTER)
    )
    try:
        delivery = db.scalar(
            update(EmailDelivery)
            .where(
                EmailDelivery.id == delivery_id, EmailDelivery.order_id == order_id,
                failed | stale,
            )
            .values(
                status=EmailDeliveryStatus.PENDING, error_message=None,
                provider=email_provider.provider_name if email_provider else EmailDelivery.provider,
                attempts=EmailDelivery.attempts + 1, last_attempt_at=now,
                provider_idempotency_key=case(
                    (failed & EmailDelivery.last_error_uncertain.is_(False), str(uuid.uuid4())),
                    else_=EmailDelivery.provider_idempotency_key,
                ),
            )
            .returning(EmailDelivery)
            .execution_options(populate_existing=True)
        )
        if delivery is None:
            current = db.scalar(select(EmailDelivery.status).where(
                EmailDelivery.id == delivery_id, EmailDelivery.order_id == order_id,
            ))
            if current is None:
                raise _error(status.HTTP_404_NOT_FOUND, "email_delivery_not_found",
                             "Email delivery not found for this order")
            raise _error(
                status.HTTP_409_CONFLICT, "email_delivery_not_failed",
                "Only failed or stale pending deliveries can be retried",
                current_status=current.value,
            )

        job = email_service.PendingEmailJob(
            delivery_id=delivery.id, attempt=delivery.attempts,
            template=delivery.template_name, recipient=delivery.recipient_email,
            key=delivery.provider_idempotency_key, payload=delivery.payload,
            event_at=delivery.event_occurred_at,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    email_service.dispatch_email_job(job, provider=email_provider)

    db.expire_all()
    refreshed = db.get(EmailDelivery, delivery_id)
    if refreshed is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "email_delivery_not_found",
            "Email delivery not found",
        )
    return AdminEmailDeliveryResponse.model_validate(refreshed)


def _read_storage_file(
    storage: StorageAdapter,
    file_key: str,
    *,
    not_found_code: str,
    not_found_message: str,
) -> bytes:
    try:
        normalized = validate_storage_key(file_key)
    except StoragePathError as exc:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            not_found_code,
            not_found_message,
        ) from exc

    try:
        return storage.read(normalized)
    except StorageObjectNotFoundError as exc:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            not_found_code,
            not_found_message,
        ) from exc
    except StorageError as exc:
        raise _error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "storage_unavailable",
            "Storage backend temporarily unavailable",
        ) from exc


def download_order_nfe_pdf(
    db: Session,
    *,
    order_id: uuid.UUID,
    storage: StorageAdapter,
) -> tuple[bytes, str]:
    order = db.scalar(
        select(Order)
        .where(Order.id == order_id)
        .options(selectinload(Order.shipment_and_invoice))
    )
    if order is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "order_not_found",
            "Order not found",
        )
    record = order.shipment_and_invoice
    if record is None or not record.nfe_pdf_url:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "document_not_found",
            "NF-e PDF not found for this order",
        )
    data = _read_storage_file(
        storage,
        record.nfe_pdf_url,
        not_found_code="document_not_found",
        not_found_message="NF-e PDF file not found in storage",
    )
    return data, f"danfe-{order.id}.pdf"


def download_order_label_pdf(
    db: Session,
    *,
    order_id: uuid.UUID,
    storage: StorageAdapter,
) -> tuple[bytes, str]:
    order = db.scalar(
        select(Order)
        .where(Order.id == order_id)
        .options(selectinload(Order.shipment_and_invoice))
    )
    if order is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "order_not_found",
            "Order not found",
        )
    record = order.shipment_and_invoice
    if record is None or not record.label_pdf_url:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "document_not_found",
            "Shipping label PDF not found for this order",
        )
    data = _read_storage_file(
        storage,
        record.label_pdf_url,
        not_found_code="document_not_found",
        not_found_message="Shipping label PDF file not found in storage",
    )
    return data, f"etiqueta-{order.id}.pdf"


def download_order_item_print(
    db: Session,
    *,
    order_id: uuid.UUID,
    item_id: uuid.UUID,
    storage: StorageAdapter,
) -> tuple[bytes, str, str]:
    order = db.get(Order, order_id)
    if order is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "order_not_found",
            "Order not found",
        )

    item = db.scalar(
        select(OrderItem).where(OrderItem.id == item_id, OrderItem.order_id == order_id)
    )
    if item is None:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "order_item_not_found",
            "Order item not found",
        )
    if not item.custom_file_key:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "custom_print_not_found",
            "Order item does not have a custom print file",
        )

    data = _read_storage_file(
        storage,
        item.custom_file_key,
        not_found_code="custom_print_not_found",
        not_found_message="Custom print file not found in storage",
    )
    spec = detect_image_format_by_magic_bytes(data)
    if spec is not None:
        media_type = spec.content_type
        ext = spec.canonical_ext
    else:
        media_type = "application/octet-stream"
        ext = "bin"

    filename = f"estampa-{order.id}-{item.id}.{ext}"
    return data, media_type, filename
