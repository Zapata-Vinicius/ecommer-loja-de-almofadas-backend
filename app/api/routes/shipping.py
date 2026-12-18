from collections import OrderedDict, deque
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.product import Product, ProductVariant
from app.schemas.shipping import (
    ShippingOptionResponse,
    ShippingQuoteRequest,
    ShippingQuoteResponse,
)
from app.services.shipping import (
    ShippingError,
    ShippingItemDimensions,
    ShippingProvider,
    ShippingRateLimitError,
    aggregate_items,
    get_shipping_provider_dep,
)

router = APIRouter(prefix="/shipping", tags=["shipping"])


class QuoteLimiter:
    """Janela móvel por IP, com memória limitada por processo."""

    def __init__(self, limit: int = 30, window: int = 60, capacity: int = 8192):
        self.limit = limit
        self.window = window
        self.capacity = capacity
        self._lock = threading.Lock()
        self._requests: OrderedDict[str, deque[float]] = OrderedDict()

    def check(self, request: Request) -> None:
        ip = request.client.host if request.client else "unknown"
        with self._lock:
            now = time.monotonic()
            times = self._requests.setdefault(ip, deque())
            self._requests.move_to_end(ip)
            if len(self._requests) > self.capacity:
                self._requests.popitem(last=False)
            while times and times[0] <= now - self.window:
                times.popleft()
            if len(times) >= self.limit:
                raise HTTPException(429, detail={"code": "shipping_rate_limited"})
            times.append(now)


quote_limiter = QuoteLimiter()


@router.post(
    "/quote", response_model=ShippingQuoteResponse, dependencies=[Depends(quote_limiter.check)]
)
def quote_shipping(
    payload: ShippingQuoteRequest,
    db: Session = Depends(get_db),
    shipping_provider: ShippingProvider = Depends(get_shipping_provider_dep),
) -> ShippingQuoteResponse:
    variant_ids = list({item.variant_id for item in payload.items})
    rows = db.execute(
        select(ProductVariant, Product)
        .join(Product, Product.id == ProductVariant.product_id)
        .where(ProductVariant.id.in_(variant_ids))
    ).all()
    variants_by_id = {variant.id: (variant, product) for variant, product in rows}

    items_with_dimensions: list[ShippingItemDimensions] = []
    for index, item in enumerate(payload.items):
        pair = variants_by_id.get(item.variant_id)
        if pair is None or pair[0].active is not True or pair[1].active is not True:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "product_unavailable",
                    "message": "Product/variant unavailable",
                    "item_index": index,
                },
            )
        variant = pair[0]
        items_with_dimensions.append(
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

    db.rollback()  # Libera a conexão antes do I/O externo.
    try:
        options = shipping_provider.quote_shipping(
            aggregate_items(items_with_dimensions), payload.dest_zip_code
        )
    except ShippingRateLimitError as exc:
        raise HTTPException(429, detail={"code": "shipping_rate_limited"}) from exc
    except ShippingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "shipping_provider_unavailable",
                "message": "Shipping provider temporarily unavailable",
            },
        ) from exc

    return ShippingQuoteResponse(
        dest_zip_code=payload.dest_zip_code,
        options=[ShippingOptionResponse.model_validate(opt) for opt in options],
    )
