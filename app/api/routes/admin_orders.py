import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.db.session import get_db
from app.models.order import FulfillmentStatus, PaymentStatus
from app.models.user import User
from app.schemas.admin_order import (
    AdminEmailDeliveryResponse,
    AdminOrderDetailResponse,
    AdminOrderListResponse,
    AdminShipmentInvoiceResponse,
    FulfillmentUpdateRequest,
)
from app.services import admin_order_service
from app.services.email import EmailProvider, get_email_provider_dep
from app.services.invoice import InvoiceProvider, get_invoice_provider_dep
from app.services.shipping import ShippingProvider, get_shipping_provider_dep
from app.services.storage_service import StorageAdapter, get_storage_adapter_dep

router = APIRouter(
    prefix="/admin/orders",
    tags=["admin-orders"],
    dependencies=[Depends(require_admin)],
)


@router.get("", response_model=AdminOrderListResponse)
def list_admin_orders(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    payment_status: PaymentStatus | None = Query(default=None),
    fulfillment_status: FulfillmentStatus | None = Query(default=None),
    q: str | None = Query(default=None, max_length=255),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> AdminOrderListResponse:
    return admin_order_service.list_admin_orders(
        db,
        limit=limit,
        offset=offset,
        payment_status=payment_status,
        fulfillment_status=fulfillment_status,
        q=q,
    )


@router.get("/{order_id}", response_model=AdminOrderDetailResponse)
def get_admin_order_detail(
    order_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> AdminOrderDetailResponse:
    return admin_order_service.get_admin_order_detail(db, order_id=order_id)


@router.post("/{order_id}/issue-nfe", response_model=AdminShipmentInvoiceResponse)
def issue_order_nfe(
    order_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    invoice_provider: InvoiceProvider = Depends(get_invoice_provider_dep),
) -> AdminShipmentInvoiceResponse:
    return admin_order_service.issue_order_nfe(
        db,
        order_id=order_id,
        invoice_provider=invoice_provider,
    )


@router.post("/{order_id}/create-label", response_model=AdminShipmentInvoiceResponse)
def create_order_label(
    order_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    shipping_provider: ShippingProvider = Depends(get_shipping_provider_dep),
) -> AdminShipmentInvoiceResponse:
    return admin_order_service.create_order_label(
        db,
        order_id=order_id,
        shipping_provider=shipping_provider,
    )


@router.patch("/{order_id}/fulfillment", response_model=AdminOrderDetailResponse)
def update_order_fulfillment(
    order_id: uuid.UUID,
    payload: FulfillmentUpdateRequest,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    email_provider: EmailProvider = Depends(get_email_provider_dep),
) -> AdminOrderDetailResponse:
    return admin_order_service.update_order_fulfillment(
        db,
        order_id=order_id,
        target_status=payload.fulfillment_status,
        admin_id=_admin.id,
        tracking_code=payload.tracking_code,
        tracking_carrier=payload.tracking_carrier,
        email_provider=email_provider,
    )


@router.post(
    "/{order_id}/emails/{delivery_id}/retry",
    response_model=AdminEmailDeliveryResponse,
)
def retry_order_email(
    order_id: uuid.UUID,
    delivery_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    email_provider: EmailProvider = Depends(get_email_provider_dep),
) -> AdminEmailDeliveryResponse:
    return admin_order_service.retry_order_email_delivery(
        db,
        order_id=order_id,
        delivery_id=delivery_id,
        email_provider=email_provider,
    )


@router.get("/{order_id}/nfe-pdf")
def download_order_nfe_pdf(
    order_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Response:
    data, filename = admin_order_service.download_order_nfe_pdf(
        db,
        order_id=order_id,
        storage=storage,
    )
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{order_id}/label-pdf")
def download_order_label_pdf(
    order_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Response:
    data, filename = admin_order_service.download_order_label_pdf(
        db,
        order_id=order_id,
        storage=storage,
    )
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{order_id}/items/{item_id}/print")
def download_order_item_print(
    order_id: uuid.UUID,
    item_id: uuid.UUID,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    storage: StorageAdapter = Depends(get_storage_adapter_dep),
) -> Response:
    data, media_type, filename = admin_order_service.download_order_item_print(
        db,
        order_id=order_id,
        item_id=item_id,
        storage=storage,
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
