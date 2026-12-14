"""Regras de negócio de pedidos (Etapa 3A).

Todo valor monetário é calculado aqui, em centavos (int), a partir do banco.
Nada vindo do cliente é usado como preço, subtotal, frete ou total.
"""

from collections import defaultdict
import re
from typing import Any
import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models.address import Address
from app.models.order import FulfillmentStatus, Order, OrderItem, PaymentStatus
from app.models.product import PrintMode, Product, ProductVariant
from app.models.user import User
from app.schemas.order import INT32_MAX, OrderCreate, OrderListResponse, OrderSummaryResponse
from app.services.storage_service import (
    StorageAdapter,
    StorageError,
    StoragePathError,
    validate_storage_key,
)
from app.services.upload_service import JPEG_SPEC, PNG_SPEC, WEBP_SPEC

# Frete fica estruturado para a Etapa 4 (provedor isolado em services/ com Mock).
SHIPPING_CENTS_PLACEHOLDER = 0

# Extensões exatamente iguais às geradas por upload_custom_print.
_UPLOAD_EXTENSIONS = sorted(
    {PNG_SPEC.canonical_ext, JPEG_SPEC.canonical_ext, WEBP_SPEC.canonical_ext}
)
_UUID4_PATTERN = (
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
_EXT_PATTERN = "|".join(re.escape(ext) for ext in _UPLOAD_EXTENSIONS)


def _error(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **extra},
    )


def _unprocessable(code: str, message: str, **extra: Any) -> HTTPException:
    return _error(status.HTTP_422_UNPROCESSABLE_CONTENT, code, message, **extra)


def custom_file_key_pattern(user_id: uuid.UUID) -> re.Pattern[str]:
    return re.compile(
        rf"^uploads/prints/{re.escape(str(user_id))}/{_UUID4_PATTERN}\.(?:{_EXT_PATTERN})$"
    )


def validate_custom_file_key(file_key: str, *, user_id: uuid.UUID) -> str:
    """Valida formato da chave de estampa personalizada.

    Aceita apenas o formato gerado pelo upload, preso ao usuário atual:
    bloqueia path traversal, chaves arbitrárias e arquivos de outro cliente.
    Não consulta o storage (ver `create_order`).
    """
    try:
        normalized = validate_storage_key(file_key)
    except StoragePathError as exc:
        raise _unprocessable("invalid_custom_file_key", "Invalid custom_file_key") from exc

    if normalized != file_key or not custom_file_key_pattern(user_id).fullmatch(file_key):
        raise _unprocessable("invalid_custom_file_key", "Invalid custom_file_key")
    return normalized


def _address_snapshot(address: Address, user: User) -> dict[str, Any]:
    return {
        "address_id": str(address.id),
        "recipient_name": user.name,
        "phone": user.phone,
        "zip_code": address.zip_code,
        "street": address.street,
        "number": address.number,
        "complement": address.complement,
        "neighborhood": address.neighborhood,
        "city": address.city,
        "state": address.state,
    }


def _validate_and_check_files(
    payload: OrderCreate, *, user: User, storage: StorageAdapter
) -> None:
    """Fase sem lock: formato + existência no storage (I/O fora da transação de estoque)."""
    checked: set[str] = set()
    for index, item in enumerate(payload.items):
        key = item.custom_file_key
        if key is None:
            continue
        try:
            validate_custom_file_key(key, user_id=user.id)
        except HTTPException as exc:
            exc.detail = {**exc.detail, "item_index": index}  # type: ignore[dict-item]
            raise
        if key in checked:
            continue
        try:
            found = storage.exists(key)
        except StoragePathError as exc:
            raise _unprocessable(
                "invalid_custom_file_key", "Invalid custom_file_key", item_index=index
            ) from exc
        except StorageError as exc:
            raise _error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "storage_unavailable",
                "Storage temporarily unavailable",
            ) from exc
        if not found:
            raise _unprocessable(
                "custom_file_not_found", "Custom file not found", item_index=index
            )
        checked.add(key)


def _validate_print_mode(product: Product, custom_file_key: str | None, index: int) -> None:
    if product.print_mode == PrintMode.READY_MADE and custom_file_key is not None:
        raise _unprocessable(
            "custom_print_not_supported",
            "Product does not accept custom prints",
            item_index=index,
        )
    if product.print_mode == PrintMode.CUSTOM and custom_file_key is None:
        raise _unprocessable(
            "custom_file_key_required",
            "custom_file_key is required for this product",
            item_index=index,
        )


def create_order(
    db: Session,
    *,
    user: User,
    payload: OrderCreate,
    storage: StorageAdapter,
) -> Order:
    # 1) Validações sem lock (inclui I/O no storage).
    _validate_and_check_files(payload, user=user, storage=storage)

    try:
        # 2) Endereço do próprio cliente.
        address = db.scalar(
            select(Address).where(
                Address.id == payload.address_id, Address.user_id == user.id
            )
        )
        if address is None:
            raise _unprocessable("invalid_address", "Invalid address")

        # 3) Lock determinístico (ordem por id evita deadlock entre pedidos).
        variant_ids = sorted({item.variant_id for item in payload.items})
        rows = db.execute(
            select(ProductVariant, Product)
            .join(Product, Product.id == ProductVariant.product_id)
            .where(ProductVariant.id.in_(variant_ids))
            .order_by(ProductVariant.id)
            .with_for_update(of=ProductVariant)
            .execution_options(populate_existing=True)
        ).all()
        locked: dict[uuid.UUID, tuple[ProductVariant, Product]] = {
            variant.id: (variant, product) for variant, product in rows
        }

        # 4) Existência, vínculo produto/variante, produto ativo e print_mode.
        requested: dict[uuid.UUID, int] = defaultdict(int)
        for index, item in enumerate(payload.items):
            pair = locked.get(item.variant_id)
            if (
                pair is None
                or pair[0].product_id != item.product_id
                or pair[1].active is not True
            ):
                raise _unprocessable(
                    "product_unavailable",
                    "Product/variant unavailable",
                    item_index=index,
                )
            _validate_print_mode(pair[1], item.custom_file_key, index)
            requested[item.variant_id] += item.quantity

        # 5) Estoque agregado por variante (NULL = sob encomenda).
        for variant_id in variant_ids:
            variant, _ = locked[variant_id]
            qty = requested[variant_id]
            if variant.stock_qty is None:
                continue
            if variant.stock_qty < qty:
                raise _error(
                    status.HTTP_409_CONFLICT,
                    "insufficient_stock",
                    "Insufficient stock",
                    variant_id=str(variant_id),
                    requested=qty,
                    available=variant.stock_qty,
                )
            variant.stock_qty -= qty

        # 6) Valores calculados no servidor, em centavos.
        order = Order(
            user_id=user.id,
            shipping_address_snapshot=_address_snapshot(address, user),
            subtotal_cents=0,
            shipping_cents=SHIPPING_CENTS_PLACEHOLDER,
            total_cents=0,
            payment_status=PaymentStatus.PENDING,
            fulfillment_status=FulfillmentStatus.PENDING_PAYMENT,
        )
        subtotal = 0
        for index, item in enumerate(payload.items):
            variant, product = locked[item.variant_id]
            unit_price = variant.price_cents
            subtotal += unit_price * item.quantity
            order.items.append(
                OrderItem(
                    product_id=product.id,
                    variant_id=variant.id,
                    position=index,
                    quantity=item.quantity,
                    unit_price_cents=unit_price,
                    product_name_snapshot=product.name,
                    sku_snapshot=variant.sku,
                    variant_attributes_snapshot=dict(variant.attributes),
                    print_mode_snapshot=product.print_mode,
                    custom_file_key=item.custom_file_key,
                )
            )

        total = subtotal + SHIPPING_CENTS_PLACEHOLDER
        if subtotal > INT32_MAX or total > INT32_MAX:
            raise _unprocessable("order_total_too_large", "Order total exceeds the allowed limit")
        order.subtotal_cents = subtotal
        order.total_cents = total

        # 7) Persistência atômica.
        db.add(order)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        raise _error(
            status.HTTP_409_CONFLICT,
            "order_conflict",
            "Order could not be created due to a concurrent change; please retry",
        ) from exc
    except Exception:
        db.rollback()
        raise

    return get_order_for_user(db, user=user, order_id=order.id)


def list_orders(
    db: Session, *, user: User, limit: int = 20, offset: int = 0
) -> OrderListResponse:
    owner_filter = Order.user_id == user.id
    total = db.scalar(select(func.count()).select_from(Order).where(owner_filter)) or 0

    item_count = (
        select(func.count(OrderItem.id))
        .where(OrderItem.order_id == Order.id)
        .correlate(Order)
        .scalar_subquery()
    )
    rows = db.execute(
        select(Order, item_count.label("item_count"))
        .where(owner_filter)
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return OrderListResponse(
        items=[
            OrderSummaryResponse(
                id=order.id,
                payment_status=order.payment_status,
                fulfillment_status=order.fulfillment_status,
                total_cents=order.total_cents,
                item_count=count,
                created_at=order.created_at,
            )
            for order, count in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


def get_order_for_user(db: Session, *, user: User, order_id: uuid.UUID) -> Order:
    # Query única com filtro de dono: pedido de outro cliente é indistinguível
    # de inexistente (404), evitando enumeração (IDOR).
    order = db.scalar(
        select(Order)
        .where(Order.id == order_id, Order.user_id == user.id)
        .options(selectinload(Order.items))
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found",
        )
    return order
