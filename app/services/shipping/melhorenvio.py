"""Provedor real de cotação de frete via API do Melhor Envio (Etapa 10)."""

from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future
from decimal import Decimal, DecimalException, ROUND_HALF_UP
import logging
import re
import threading
import time
from typing import TYPE_CHECKING, Any

import httpx

from app.services.shipping.base import (
    LabelResult,
    ShippingError,
    ShippingItemDimensions,
    ShippingOption,
    ShippingRateLimitError,
    aggregate_items,
)

if TYPE_CHECKING:
    from app.models.order import Order

logger = logging.getLogger(__name__)

MELHOR_ENVIO_SANDBOX_BASE_URL = "https://sandbox.melhorenvio.com.br"
MELHOR_ENVIO_PRODUCTION_BASE_URL = "https://melhorenvio.com.br"
MELHOR_ENVIO_CALCULATE_PATH = "/api/v2/me/shipment/calculate"

DEFAULT_TIMEOUT_SECONDS = 8.0
DEFAULT_CACHE_TTL_SECONDS = 300.0
DEFAULT_CACHE_MAX_SIZE = 512
_HTTP_SLOTS = threading.BoundedSemaphore(8)
_INT32_MAX = 2_147_483_647
_MAX_PRICE = Decimal("21474836.47")
_MAX_SHIPPING_NAME = 120  # orders.shipping_service_name e orders.shipping_carrier

_CacheKey = tuple[Any, ...]


class _BoundedTTLCache:
    """Cache em memória thread-safe com TTL e política LRU limitada."""

    def __init__(self, *, max_size: int = DEFAULT_CACHE_MAX_SIZE) -> None:
        self._max_size = max_size
        self._lock = threading.RLock()
        self._pending: dict[_CacheKey, Future[list[ShippingOption]]] = {}
        self._entries: OrderedDict[_CacheKey, tuple[float, tuple[ShippingOption, ...]]] = (
            OrderedDict()
        )

    def get(self, key: _CacheKey, *, now: float | None = None) -> list[ShippingOption] | None:
        current = time.monotonic() if now is None else now
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, options = entry
            if current >= expires_at:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return list(options)

    def set(
        self,
        key: _CacheKey,
        options: list[ShippingOption],
        *,
        ttl_seconds: float,
        now: float | None = None,
    ) -> None:
        if not options or ttl_seconds <= 0 or self._max_size <= 0:
            return
        current = time.monotonic() if now is None else now
        with self._lock:
            self._entries[key] = (current + ttl_seconds, tuple(options))
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_size:
                self._entries.popitem(last=False)

    def get_or_load(
        self, key: _CacheKey, ttl: float, load: Callable[[], list[ShippingOption]]
    ) -> list[ShippingOption]:
        with self._lock:
            cached = self.get(key)
            if cached is not None:
                return cached
            future = self._pending.get(key)
            leader = future is None
            if future is None:
                future = self._pending[key] = Future()
        if not leader:
            return list(future.result())

        try:
            result = load()
            self.set(key, result, ttl_seconds=ttl)
            future.set_result(result)
            return list(result)
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self._lock:
                del self._pending[key]

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_QUOTE_CACHE = _BoundedTTLCache(max_size=DEFAULT_CACHE_MAX_SIZE)


def clear_quote_cache() -> None:
    """Limpa o cache em memória de cotações do Melhor Envio."""
    _QUOTE_CACHE.clear()


def _parse_positive_cents(raw_value: Any) -> int | None:
    if not isinstance(raw_value, (str, int, Decimal)) or isinstance(raw_value, bool):
        return None
    try:
        if isinstance(raw_value, str):
            if len(raw_value) > 64 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw_value):
                return None
        amount = Decimal(raw_value)
        if not amount.is_finite() or not 0 < amount <= _MAX_PRICE:
            return None
        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (DecimalException, ValueError, OverflowError):
        return None
    return cents if 0 < cents <= _INT32_MAX else None


def _parse_positive_days(raw_value: Any) -> int | None:
    if isinstance(raw_value, str):
        if not re.fullmatch(r"[0-9]{1,10}", raw_value):
            return None
        raw_value = int(raw_value)  # No máximo dez dígitos ASCII.
    if type(raw_value) is not int or not 0 < raw_value <= _INT32_MAX:
        return None
    return raw_value


class MelhorEnvioShippingProvider:
    """Adapter isolado para cotação de frete no Melhor Envio (API v2)."""

    def __init__(
        self,
        *,
        env: str,
        token: str,
        origin_cep: str,
        user_agent: str,
        allowed_services: list[str] | tuple[str, ...] = (),
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        cache: _BoundedTTLCache | None = None,
    ) -> None:
        self._env = env.strip().lower()
        self._base_url = (
            MELHOR_ENVIO_PRODUCTION_BASE_URL
            if self._env == "production"
            else MELHOR_ENVIO_SANDBOX_BASE_URL
        )
        self._token = token.strip()
        self._origin_cep = origin_cep.strip().replace("-", "")
        self._user_agent = user_agent.strip()
        self._allowed_services = frozenset(
            svc.strip() for svc in allowed_services if svc.strip()
        )
        self._timeout_seconds = timeout_seconds
        self._cache_ttl_seconds = cache_ttl_seconds
        self._cache = _QUOTE_CACHE if cache is None else cache

    def _build_cache_key(
        self,
        items_with_dimensions: list[ShippingItemDimensions],
        dest_zip_code: str,
    ) -> _CacheKey:
        items_key = tuple(
            sorted(
                (
                    str(item.variant_id),
                    item.quantity,
                    item.weight_grams,
                    item.height_cm,
                    item.width_cm,
                    item.length_cm,
                    item.unit_price_cents,
                )
                for item in items_with_dimensions
            )
        )
        return (
            "melhorenvio",
            self._env,
            self._origin_cep,
            dest_zip_code,
            tuple(sorted(self._allowed_services)),
            items_key,
        )

    def _build_payload(
        self,
        items_with_dimensions: list[ShippingItemDimensions],
        dest_zip_code: str,
    ) -> dict[str, Any]:
        products: list[dict[str, Any]] = []
        for item in items_with_dimensions:
            weight_kg = Decimal(item.weight_grams) / Decimal(1000)
            insurance_brl = Decimal(item.unit_price_cents) / Decimal(100)
            products.append(
                {
                    "id": str(item.variant_id),
                    "width": item.width_cm,
                    "height": item.height_cm,
                    "length": item.length_cm,
                    "weight": float(weight_kg),
                    "insurance_value": float(insurance_brl),
                    "quantity": item.quantity,
                }
            )
        return {
            "from": {"postal_code": self._origin_cep},
            "to": {"postal_code": dest_zip_code},
            "products": products,
        }

    def _parse_response(self, raw_data: Any) -> list[ShippingOption]:
        if not isinstance(raw_data, list):
            raise ShippingError("Unexpected response format from Melhor Envio")

        options: list[ShippingOption] = []
        for entry in raw_data:
            if not isinstance(entry, dict):
                continue
            if entry.get("error"):
                continue

            raw_id = entry.get("id")
            if type(raw_id) is int and 0 < raw_id < 10**64:
                service_id = str(raw_id)
            elif isinstance(raw_id, str) and re.fullmatch(r"[1-9][0-9]{0,63}", raw_id):
                service_id = raw_id
            else:
                continue

            raw_price = entry.get("custom_price")
            if raw_price is None:
                raw_price = entry.get("price")
            price_cents = _parse_positive_cents(raw_price)
            if price_cents is None:
                continue

            raw_days = entry.get("custom_delivery_time")
            if raw_days in (None, ""):
                raw_days = entry.get("delivery_time")
            delivery_days = _parse_positive_days(raw_days)
            if delivery_days is None:
                continue

            name = entry.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            service_name = name.strip()

            company = entry.get("company")
            carrier = ""
            if isinstance(company, dict):
                company_name = company.get("name")
                if isinstance(company_name, str):
                    carrier = company_name.strip()
            if not carrier:
                carrier = "Melhor Envio"
            if any(
                len(s) > _MAX_SHIPPING_NAME or not s.isprintable()
                for s in (carrier, service_name)
            ):
                continue

            options.append(
                ShippingOption(
                    service_code=service_id,
                    service_id=service_id,
                    service_name=service_name,
                    carrier=carrier,
                    price_cents=price_cents,
                    estimated_days=delivery_days,
                    provider="melhorenvio",
                )
            )

        if raw_data and not options:
            raise ShippingError("Melhor Envio returned no valid shipping options")
        if self._allowed_services:
            options = [opt for opt in options if opt.service_id in self._allowed_services]
        options.sort(key=lambda opt: (opt.price_cents, opt.estimated_days, opt.service_id))
        return options

    def quote_shipping(
        self,
        items_with_dimensions: list[ShippingItemDimensions],
        dest_zip_code: str,
    ) -> list[ShippingOption]:
        if not items_with_dimensions:
            return []

        normalized_dest = dest_zip_code.strip().replace("-", "")
        items = aggregate_items(items_with_dimensions)
        cache_key = self._build_cache_key(items, normalized_dest)
        return self._cache.get_or_load(
            cache_key, self._cache_ttl_seconds, lambda: self._fetch(items, normalized_dest)
        )

    def _fetch(
        self, items_with_dimensions: list[ShippingItemDimensions], normalized_dest: str
    ) -> list[ShippingOption]:
        url = f"{self._base_url}{MELHOR_ENVIO_CALCULATE_PATH}"
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._token}",
            "User-Agent": self._user_agent,
        }
        payload = self._build_payload(items_with_dimensions, normalized_dest)

        if not _HTTP_SLOTS.acquire(blocking=False):
            raise ShippingRateLimitError("Shipping concurrency limit exceeded")
        try:
            with httpx.Client(timeout=self._timeout_seconds) as client:
                response = client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            logger.warning(
                "Melhor Envio quote timeout (env=%s, dest_cep_prefix=%s)",
                self._env,
                normalized_dest[:5],
            )
            raise ShippingError("Melhor Envio request timed out") from exc
        except httpx.RequestError as exc:
            logger.warning(
                "Melhor Envio quote network error (env=%s, error_type=%s)",
                self._env,
                type(exc).__name__,
            )
            raise ShippingError("Melhor Envio network error") from exc
        finally:
            _HTTP_SLOTS.release()

        if response.status_code == 429:
            raise ShippingRateLimitError("Melhor Envio returned HTTP 429")
        if response.status_code >= 500:
            logger.warning(
                "Melhor Envio quote unavailable (env=%s, status=%s)",
                self._env,
                response.status_code,
            )
            raise ShippingError(f"Melhor Envio returned HTTP {response.status_code}")

        if response.status_code < 200 or response.status_code >= 300:
            logger.warning(
                "Melhor Envio quote rejected (env=%s, status=%s)",
                self._env,
                response.status_code,
            )
            raise ShippingError(f"Melhor Envio returned HTTP {response.status_code}")

        try:
            raw_data = response.json(parse_float=Decimal)
        except (ValueError, DecimalException, OverflowError, RecursionError) as exc:
            logger.warning(
                "Melhor Envio quote returned invalid JSON (env=%s, status=%s)",
                self._env,
                response.status_code,
            )
            raise ShippingError("Invalid JSON response from Melhor Envio") from exc

        return self._parse_response(raw_data)

    def create_label(self, order: "Order", nfe_key: str) -> LabelResult:
        raise ShippingError(
            "Automatic label creation is not enabled for Melhor Envio in this stage"
        )
