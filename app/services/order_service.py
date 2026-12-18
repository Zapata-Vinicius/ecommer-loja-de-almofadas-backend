"""Regras de negócio de pedidos (Etapas 3A e 4A).

Todo valor monetário é calculado aqui, em centavos (int), a partir do banco
e do ShippingProvider. Nada vindo do cliente é usado como preço, subtotal,
frete ou total.
"""

from collections import defaultdict
import hashlib
import json
import logging
import re
from typing import Any
import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models.address import Address
from app.models.idempotency_key import IdempotencyKey, WEBHOOK_IDEMPOTENCY_PREFIX
from app.models.order import FulfillmentStatus, Order, OrderItem, PaymentStatus
from app.models.product import PrintMode, Product, ProductVariant
from app.models.user import User
from app.schemas.order import INT32_MAX, OrderCreate, OrderListResponse, OrderSummaryResponse
from app.services.shipping import (
    ShippingError,
    ShippingItemDimensions,
    ShippingProvider,
    ShippingRateLimitError,
    aggregate_items,
    get_shipping_provider,
)
from app.services.storage_service import (
    StorageAdapter,
    StorageError,
    StoragePathError,
    validate_storage_key,
)
from app.services.upload_service import JPEG_SPEC, PNG_SPEC, WEBP_SPEC

MAX_IDEMPOTENCY_KEY_LENGTH = 128
logger = logging.getLogger(__name__)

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


def validate_idempotency_key(raw_key: str | None) -> str | None:
    if raw_key is None:
        return None
    if (
        not raw_key
        or raw_key != raw_key.strip()
        or len(raw_key) > MAX_IDEMPOTENCY_KEY_LENGTH
        or not all(0x21 <= ord(ch) <= 0x7E for ch in raw_key)
    ):
        raise _unprocessable(
            "invalid_idempotency_key",
            "Idempotency-Key must be 1..128 printable ASCII characters without spaces",
        )
    if raw_key.startswith(WEBHOOK_IDEMPOTENCY_PREFIX):
        raise _unprocessable("invalid_idempotency_key", "Idempotency-Key uses a reserved prefix")
    return raw_key


def compute_order_request_hash(payload: OrderCreate) -> str:
    canonical = json.dumps(
        # O alias já foi normalizado para o campo presente nos hashes pré-Etapa 10.
        payload.model_dump(mode="json", exclude={"shipping_service_id"}),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def custom_file_key_pattern(user_id: uuid.UUID) -> re.Pattern[str]:
    return re.compile(
        rf"^uploads/prints/{re.escape(str(user_id))}/{_UUID4_PATTERN}\.(?:{_EXT_PATTERN})$"
    )


def validate_custom_file_key(file_key: str, *, user_id: uuid.UUID) -> str:
    """Valida formato da chave de estampa personalizada.

    Aceita apenas o formato gerado pelo upload, preso ao usuário atual:
    bloqueia path traversal, chaves arbitrárias e arquivos de outro cliente.
    Não consulta o storage (ver `create_order_with_idempotency`).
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


def restore_order_stock(db: Session, order: Order) -> None:
    """Devolve estoque efetivamente reservado/baixado por um pedido."""
    order.stock_reserved = False
    qty_by_variant: dict[uuid.UUID, int] = defaultdict(int)
    has_legacy_items = False
    for item in order.items:
        if item.reserved_stock_qty is None:
            has_legacy_items = True
        elif item.reserved_stock_qty:
            qty_by_variant[item.variant_id] += item.reserved_stock_qty
            item.reserved_stock_qty = 0

    if has_legacy_items:
        logger.warning(
            "Order has items without a recorded stock reservation",
            extra={"order_id": str(order.id)},
        )

    variant_ids = sorted(qty_by_variant.keys())
    if not variant_ids:
        return

    variants = db.scalars(
        select(ProductVariant)
        .where(ProductVariant.id.in_(variant_ids))
        .order_by(ProductVariant.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for variant in variants:
        if variant.stock_qty is not None:
            variant.stock_qty += qty_by_variant[variant.id]


def reserve_order_stock(db: Session, order: Order) -> None:
    """Reserve every tracked item atomically while the caller holds the order lock."""
    if order.stock_reserved:
        return

    items_by_variant: dict[uuid.UUID, list[OrderItem]] = defaultdict(list)
    for item in order.items:
        # Older orders may already hold stock without a recorded reservation.
        if item.reserved_stock_qty is not None and item.reserved_stock_qty < item.quantity:
            items_by_variant[item.variant_id].append(item)

    if items_by_variant:
        variants = db.scalars(
            select(ProductVariant)
            .where(ProductVariant.id.in_(items_by_variant))
            .order_by(ProductVariant.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
        for variant in variants:
            if variant.stock_qty is None:
                continue
            items = items_by_variant[variant.id]
            requested = sum(item.quantity - (item.reserved_stock_qty or 0) for item in items)
            if variant.stock_qty < requested:
                raise _insufficient_stock(variant, requested)
        for variant in variants:
            if variant.stock_qty is None:
                continue
            for item in items_by_variant[variant.id]:
                variant.stock_qty -= item.quantity - (item.reserved_stock_qty or 0)
                item.reserved_stock_qty = item.quantity

    order.stock_reserved = True


def _insufficient_stock(variant: ProductVariant, requested: int) -> HTTPException:
    return _error(
        status.HTTP_409_CONFLICT,
        "insufficient_stock",
        "Insufficient stock",
        variant_id=str(variant.id),
        requested=requested,
        available=variant.stock_qty,
    )


def _resolve_existing_idempotency(
    db: Session,
    *,
    user: User,
    key: str,
    request_hash: str,
) -> Order | None:
    existing = db.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.user_id == user.id,
            IdempotencyKey.key == key,
        )
    )
    if existing is None:
        return None
    if existing.request_hash != request_hash:
        raise _error(
            status.HTTP_409_CONFLICT,
            "idempotency_key_mismatch",
            "Idempotency-Key was already used with a different request payload",
        )
    return get_order_for_user(db, user=user, order_id=existing.order_id)


def _shipping_snapshot(
    db: Session, payload: OrderCreate, user_id: uuid.UUID,
    variant_ids: list[uuid.UUID], *, lock: bool,
) -> tuple[Address, dict[uuid.UUID, tuple[ProductVariant, Product]], list[ShippingItemDimensions]]:
    address = db.scalar(
        select(Address).where(Address.id == payload.address_id, Address.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if address is None:
        raise _unprocessable("invalid_address", "Invalid address")

    stmt = (
        select(ProductVariant, Product)
        .join(Product, Product.id == ProductVariant.product_id)
        .where(ProductVariant.id.in_(variant_ids))
        .order_by(ProductVariant.id)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update(of=ProductVariant)
    variants = {v.id: (v, p) for v, p in db.execute(stmt)}
    dimensions = []
    for index, item in enumerate(payload.items):
        pair = variants.get(item.variant_id)
        if (
            pair is None or pair[0].product_id != item.product_id
            or not pair[0].active or not pair[1].active
        ):
            raise _unprocessable(
                "product_unavailable", "Product/variant unavailable", item_index=index
            )
        variant, product = pair
        _validate_print_mode(product, item.custom_file_key, index)
        dimensions.append(
            ShippingItemDimensions(
                variant_id=variant.id,
                quantity=item.quantity,
                weight_grams=variant.weight_grams,
                height_cm=variant.height_cm,
                width_cm=variant.width_cm,
                length_cm=variant.length_cm,
                unit_price_cents=variant.price_cents,
            )
        )
    return address, variants, aggregate_items(dimensions)


def create_order_with_idempotency(
    db: Session,
    *,
    user: User,
    payload: OrderCreate,
    storage: StorageAdapter,
    shipping_provider: ShippingProvider | None = None,
    idempotency_key: str | None = None,
) -> tuple[Order, bool]:
    if user.email_verified_at is None:
        raise _error(
            status.HTTP_403_FORBIDDEN,
            "email_not_verified",
            "Verify your email address before placing an order",
        )

    provider = shipping_provider or get_shipping_provider()
    validated_key = validate_idempotency_key(idempotency_key)
    request_hash = compute_order_request_hash(payload) if validated_key is not None else None

    # 0) Fast-path de idempotência antes de qualquer I/O ou lock.
    if validated_key is not None and request_hash is not None:
        existing_order = _resolve_existing_idempotency(
            db, user=user, key=validated_key, request_hash=request_hash
        )
        if existing_order is not None:
            return existing_order, True

    # Validações sem lock (inclui I/O no storage e cotação de frete).
    _validate_and_check_files(payload, user=user, storage=storage)

    user_id = user.id
    variant_ids = sorted({item.variant_id for item in payload.items})
    try:
        address, _, dimensions = _shipping_snapshot(
            db, payload, user_id, variant_ids, lock=False
        )
        for attempt in range(2):
            dest = address.zip_code.replace("-", "")
            # Somente valores imutáveis atravessam o rollback. Não acessar ORM no HTTP.
            db.rollback()
            try:
                options = provider.quote_shipping(dimensions, dest)
            except ShippingRateLimitError as exc:
                raise _error(429, "shipping_rate_limited", "Shipping rate limit exceeded") from exc
            except ShippingError as exc:
                raise _error(
                    503, "shipping_provider_unavailable", "Shipping provider temporarily unavailable"
                ) from exc

            address, locked, current = _shipping_snapshot(
                db, payload, user_id, variant_ids, lock=True
            )
            if validated_key is not None and request_hash is not None:
                existing_order = _resolve_existing_idempotency(
                    db, user=user, key=validated_key, request_hash=request_hash
                )
                if existing_order is not None:
                    order_id = existing_order.id
                    db.rollback()
                    return get_order_for_user(db, user=user, order_id=order_id), True

            if current == dimensions and address.zip_code.replace("-", "") == dest:
                break
            if attempt:
                raise _error(409, "shipping_quote_changed", "Shipping data changed; retry checkout")
            dimensions = current

        selected_shipping = next(
            (opt for opt in options if payload.shipping_service_id in (opt.service_id, opt.service_code)),
            None,
        )
        if selected_shipping is None:
            raise _unprocessable("invalid_shipping_service", "Selected shipping service is not available")
        requested = {item.variant_id: item.quantity for item in current}

        # Valida disponibilidade de estoque sem baixar antes do pagamento (NULL = sob encomenda).
        for variant_id in variant_ids:
            variant, _ = locked[variant_id]
            qty = requested[variant_id]
            if variant.stock_qty is None:
                continue
            if variant.stock_qty < qty:
                raise _insufficient_stock(variant, qty)

        # Valores calculados no servidor, em centavos.
        shipping_cents = selected_shipping.price_cents
        order = Order(
            user_id=user.id,
            shipping_address_snapshot=_address_snapshot(address, user),
            subtotal_cents=0,
            shipping_cents=shipping_cents,
            total_cents=0,
            shipping_provider=selected_shipping.provider,
            shipping_service_id=selected_shipping.service_id,
            shipping_service_code=selected_shipping.service_code,
            shipping_service_name=selected_shipping.service_name,
            shipping_carrier=selected_shipping.carrier,
            shipping_estimated_days=selected_shipping.estimated_days,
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
                    reserved_stock_qty=0,
                    unit_price_cents=unit_price,
                    product_name_snapshot=product.name,
                    sku_snapshot=variant.sku,
                    variant_attributes_snapshot=dict(variant.attributes),
                    print_mode_snapshot=product.print_mode,
                    custom_file_key=item.custom_file_key,
                )
            )

        total = subtotal + shipping_cents
        if subtotal > INT32_MAX or shipping_cents < 0 or total > INT32_MAX:
            raise _unprocessable("order_total_too_large", "Order total exceeds the allowed limit")
        order.subtotal_cents = subtotal
        order.total_cents = total

        # Persistência atômica (pedido + chave de idempotência na mesma transação).
        db.add(order)
        if validated_key is not None and request_hash is not None:
            db.flush()
            db.add(
                IdempotencyKey(
                    user_id=user.id,
                    key=validated_key,
                    request_hash=request_hash,
                    order_id=order.id,
                )
            )
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        if validated_key is not None and request_hash is not None:
            existing_order = _resolve_existing_idempotency(
                db, user=user, key=validated_key, request_hash=request_hash
            )
            if existing_order is not None:
                return existing_order, True
        raise _error(
            status.HTTP_409_CONFLICT,
            "order_conflict",
            "Order could not be created due to a concurrent change; please retry",
        ) from exc
    except Exception:
        db.rollback()
        raise

    return get_order_for_user(db, user=user, order_id=order.id), False


def create_order(
    db: Session,
    *,
    user: User,
    payload: OrderCreate,
    storage: StorageAdapter,
    shipping_provider: ShippingProvider | None = None,
    idempotency_key: str | None = None,
) -> Order:
    order, _ = create_order_with_idempotency(
        db,
        user=user,
        payload=payload,
        storage=storage,
        shipping_provider=shipping_provider,
        idempotency_key=idempotency_key,
    )
    return order


def list_orders(
    db: Session, *, user: User, limit: int = 20, offset: int = 0
) -> OrderListResponse:
    visible_filter = (
        Order.user_id == user.id,
        or_(Order.payment_status != PaymentStatus.PENDING, Order.payment_provider.is_not(None)),
    )
    total = db.scalar(select(func.count()).select_from(Order).where(*visible_filter)) or 0

    item_count = (
        select(func.count(OrderItem.id))
        .where(OrderItem.order_id == Order.id)
        .correlate(Order)
        .scalar_subquery()
    )
    rows = db.execute(
        select(Order, item_count.label("item_count"))
        .where(*visible_filter)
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


def cancel_draft_order(db: Session, *, user: User, order_id: uuid.UUID) -> None:
    try:
        order = db.scalar(
            select(Order)
            .where(Order.id == order_id, Order.user_id == user.id)
            .options(selectinload(Order.items))
            .with_for_update()
        )
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found",
            )
        if (
            order.payment_provider is not None
            or order.external_payment_id is not None
            or order.mp_preference_id is not None
            or order.payment_status not in (PaymentStatus.PENDING, PaymentStatus.FAILED)
        ):
            raise _error(
                status.HTTP_409_CONFLICT,
                "order_not_deletable",
                "Only orders without an issued checkout can be cancelled here",
                payment_status=order.payment_status.value,
            )
        if order.payment_status == PaymentStatus.PENDING:
            restore_order_stock(db, order)
            order.payment_status = PaymentStatus.FAILED
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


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
