"""Integração com o Mercado Pago (Checkout Pro) isolada em app/services/payment."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import logging
import re
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

import httpx

from app.core.config import DEFAULT_MOCK_WEBHOOK_SECRET
from app.services.payment.base import (
    CheckoutResponse,
    PaymentError,
    PaymentEvent,
    WebhookPayloadError,
    WebhookSignatureError,
)

if TYPE_CHECKING:
    from app.models.order import Order

logger = logging.getLogger(__name__)

MERCADOPAGO_API_BASE_URL = "https://api.mercadopago.com"
DEFAULT_TIMEOUT_SECONDS = 15.0
MAX_ORDER_AMOUNT = Decimal("21474836.47")
SIGNATURE_HEX = re.compile(r"[0-9a-fA-F]{64}")


class MercadoPagoUnavailable(PaymentError):
    """The provider could not respond or returned a transient error."""


class MercadoPagoPaymentNotFound(PaymentError):
    """The provider did not find the requested payment."""


@dataclass(frozen=True)
class MercadoPagoPreferenceResult:
    preference_id: str
    checkout_url: str
    init_point: str | None
    sandbox_init_point: str | None
    environment: Literal["sandbox", "production"]


@dataclass(frozen=True)
class MercadoPagoPaymentDetails:
    payment_id: str
    status: str
    status_detail: str | None
    external_reference: str | None
    amount_cents: int
    currency_id: str | None
    paid_at: datetime | None
    updated_at: datetime | None = None


def _get_header_ci(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def compute_mercadopago_signature(
    *,
    data_id: str | None,
    request_id: str | None,
    ts: str,
    secret: str,
) -> str:
    pairs = (("id", data_id), ("request-id", request_id), ("ts", ts))
    manifest = "".join(f"{key}:{value.strip()};" for key, value in pairs if value and value.strip())
    return hmac.new(
        secret.encode("utf-8"),
        manifest.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_mercadopago_signature(
    headers: Mapping[str, str],
    *,
    data_id: str | None,
    secret: str,
) -> None:
    """Valida assinatura oficial HMAC-SHA256 do Mercado Pago.

    Manifest: `id:{data_id};request-id:{x_request_id};ts:{ts};`
    """
    if not secret.strip() or secret.strip() == DEFAULT_MOCK_WEBHOOK_SECRET:
        raise WebhookSignatureError("Webhook secret is not configured")

    raw_signature = _get_header_ci(headers, "x-signature")
    request_id = _get_header_ci(headers, "x-request-id")
    if not raw_signature:
        raise WebhookSignatureError("Missing x-signature header")

    parts: dict[str, str] = {}
    for segment in raw_signature.split(","):
        if "=" not in segment:
            continue
        k, v = segment.split("=", 1)
        parts[k.strip().lower()] = v.strip()

    ts = parts.get("ts")
    v1 = parts.get("v1")
    if not ts or not ts.isascii() or not ts.isdecimal() or not v1 or not SIGNATURE_HEX.fullmatch(v1):
        raise WebhookSignatureError("Malformed x-signature header")

    expected = compute_mercadopago_signature(
        data_id=data_id,
        request_id=request_id,
        ts=ts,
        secret=secret,
    )
    if not hmac.compare_digest(expected, v1.lower()):
        raise WebhookSignatureError("Invalid Mercado Pago webhook signature")


def _parse_iso_datetime(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _amount_to_cents(raw: Any) -> int:
    try:
        amount = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise PaymentError("Invalid monetary amount from Mercado Pago") from None
    if (
        not amount.is_finite()
        or not 0 <= amount <= MAX_ORDER_AMOUNT
        or amount.as_tuple().exponent < -2
    ):
        raise PaymentError("Invalid monetary amount from Mercado Pago")
    return int(amount.scaleb(2))


class MercadoPagoPaymentProvider:
    """Provedor de pagamento Mercado Pago (Checkout Pro) via httpx."""

    provider_name: str = "mercadopago"

    def __init__(
        self,
        *,
        access_token: str,
        mp_env: Literal["sandbox", "production"] = "sandbox",
        webhook_secret: str,
        frontend_url: str = "",
        backend_public_url: str = "",
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._access_token = access_token.strip()
        self._mp_env: Literal["sandbox", "production"] = mp_env
        self._webhook_secret = webhook_secret
        self._frontend_url = frontend_url.strip().rstrip("/")
        self._backend_public_url = backend_public_url.strip().rstrip("/")
        self._timeout = timeout

    @property
    def environment(self) -> Literal["sandbox", "production"]:
        return self._mp_env

    def _auth_headers(self) -> dict[str, str]:
        if not self._access_token:
            raise PaymentError("MERCADOPAGO_ACCESS_TOKEN is not configured")
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
        }

    def build_preference_payload(
        self, order: "Order", *, frontend_url: str | None = None
    ) -> dict[str, Any]:
        if not order.items:
            raise PaymentError("Order has no items")

        subtotal_cents = sum(item.unit_price_cents * item.quantity for item in order.items)
        if subtotal_cents + order.shipping_cents != order.total_cents:
            raise PaymentError("Preference total does not match order total")

        items = [
            {
                "title": item.product_name_snapshot,
                "quantity": item.quantity,
                "unit_price": float(Decimal(item.unit_price_cents).scaleb(-2)),
                "currency_id": "BRL",
            }
            for item in order.items
        ]

        payload: dict[str, Any] = {
            "items": items,
            "external_reference": str(order.id),
        }

        if order.shipping_cents > 0:
            items.append({
                "title": "Frete",
                "quantity": 1,
                "unit_price": float(Decimal(order.shipping_cents).scaleb(-2)),
                "currency_id": "BRL",
            })

        effective_frontend_url = (frontend_url or self._frontend_url).strip().rstrip("/")
        if effective_frontend_url:
            order_id_str = str(order.id)
            payload["back_urls"] = {
                "success": f"{effective_frontend_url}/checkout/sucesso?order_id={order_id_str}",
                "pending": f"{effective_frontend_url}/checkout/pendente?order_id={order_id_str}",
                "failure": f"{effective_frontend_url}/checkout/erro?order_id={order_id_str}",
            }
            if effective_frontend_url.lower().startswith("https://"):
                payload["auto_return"] = "approved"

        if self._backend_public_url and self._backend_public_url.lower().startswith("https://"):
            payload["notification_url"] = (
                f"{self._backend_public_url}/api/v1/webhooks/mercadopago"
            )
        elif self._mp_env == "sandbox":
            logger.warning("Mercado Pago sandbox preference has no public notification URL")

        return payload

    def _request(
        self,
        method: str,
        path: str,
        *,
        operation: str,
        payload: dict[str, Any] | None = None,
    ) -> httpx.Response:
        headers = self._auth_headers()

        async def request() -> httpx.Response:
            async with asyncio.timeout(self._timeout):
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    return await client.request(
                        method, f"{MERCADOPAGO_API_BASE_URL}{path}", headers=headers, json=payload
                    )

        try:
            return asyncio.run(request())
        except (httpx.HTTPError, TimeoutError):
            logger.error("Mercado Pago %s request failed", operation, extra={"mp_operation": operation})
            raise MercadoPagoUnavailable("Failed to communicate with Mercado Pago") from None

    @staticmethod
    def _check_response(response: httpx.Response, *, operation: str) -> None:
        if response.is_success:
            return
        logger.error(
            "Mercado Pago %s returned HTTP %s", operation, response.status_code,
            extra={"mp_operation": operation, "mp_http_status": response.status_code},
        )
        if response.status_code == 429 or response.is_server_error:
            raise MercadoPagoUnavailable("Mercado Pago temporarily unavailable")
        raise PaymentError("Mercado Pago rejected the request")

    def create_preference(
        self, order: "Order", *, frontend_url: str | None = None
    ) -> MercadoPagoPreferenceResult:
        response = self._request(
            "POST", "/checkout/preferences", operation="create_preference",
            payload=self.build_preference_payload(order, frontend_url=frontend_url),
        )
        data = self._response_object(response, operation="create_preference")
        return self._read_preference(data)

    def fetch_preference(self, preference_id: str, order: "Order") -> MercadoPagoPreferenceResult:
        response = self._request(
            "GET", f"/checkout/preferences/{quote(preference_id, safe='')}", operation="fetch_preference"
        )
        data = self._response_object(response, operation="fetch_preference")
        items = data.get("items")
        if data.get("id") != preference_id or data.get("external_reference") != str(order.id):
            raise PaymentError("Mercado Pago returned a preference for a different order")
        if not isinstance(items, list) or not items:
            raise PaymentError("Mercado Pago preference has no items")
        total_cents = 0
        for item in items:
            if not isinstance(item, dict):
                raise PaymentError("Invalid Mercado Pago preference item")
            quantity = item.get("quantity")
            if type(quantity) is not int or quantity <= 0 or item.get("currency_id") != "BRL":
                raise PaymentError("Invalid Mercado Pago preference item")
            total_cents += quantity * _amount_to_cents(item.get("unit_price"))
        if total_cents != order.total_cents:
            raise PaymentError("Existing preference total does not match order total")
        return self._read_preference(data)

    @classmethod
    def _response_object(cls, response: httpx.Response, *, operation: str) -> dict[str, Any]:
        cls._check_response(response, operation=operation)
        try:
            data = response.json(parse_float=Decimal)
        except ValueError:
            raise PaymentError("Invalid JSON response from Mercado Pago") from None
        if not isinstance(data, dict):
            raise PaymentError("Unexpected response payload from Mercado Pago")
        return data

    def _read_preference(self, data: dict[str, Any]) -> MercadoPagoPreferenceResult:
        preference_id = data.get("id")
        init_point = data.get("init_point")
        sandbox_init_point = data.get("sandbox_init_point")
        use_sandbox_url = (
            self._mp_env == "sandbox" and not self._access_token.startswith("APP_USR-")
        )
        checkout_url = sandbox_init_point if use_sandbox_url else init_point

        if not isinstance(preference_id, str) or not 0 < len(preference_id.strip()) <= 255:
            raise PaymentError("Mercado Pago response missing preference id")
        if not isinstance(checkout_url, str) or not 0 < len(checkout_url.strip()) <= 2048:
            raise PaymentError(
                f"Mercado Pago response missing checkout URL for env={self._mp_env}"
            )

        return MercadoPagoPreferenceResult(
            preference_id=preference_id.strip(),
            checkout_url=checkout_url.strip(),
            init_point=init_point if isinstance(init_point, str) else None,
            sandbox_init_point=(
                sandbox_init_point if isinstance(sandbox_init_point, str) else None
            ),
            environment=self._mp_env,
        )

    def create_checkout(self, order: "Order") -> CheckoutResponse:
        pref = self.create_preference(order)
        return CheckoutResponse(
            provider=self.provider_name,
            external_payment_id=pref.preference_id,
            checkout_url=pref.checkout_url,
            pix_qr_code=None,
        )

    def fetch_payment(self, payment_id: str) -> MercadoPagoPaymentDetails:
        response = self._request("GET", f"/v1/payments/{payment_id}", operation="fetch_payment")
        if response.status_code == 404:
            raise MercadoPagoPaymentNotFound("Mercado Pago payment not found")
        data = self._response_object(response, operation="fetch_payment")
        if str(data.get("id")) != payment_id:
            raise PaymentError("Mercado Pago returned a different payment ID")

        raw_status = data.get("status")
        if not isinstance(raw_status, str) or not raw_status.strip():
            raise PaymentError("Mercado Pago payment payload missing status")

        payment_status = raw_status.strip().lower()
        if payment_status == "approved":
            try:
                refunded = Decimal(str(data.get("transaction_amount_refunded", 0)))
            except InvalidOperation:
                refunded = Decimal(0)
            if refunded.is_finite() and refunded > 0:
                logger.warning(
                    "Mercado Pago partial refund requires manual review",
                    extra={"event": "mp_partial_refund", "mp_payment_id": payment_id},
                )

        raw_ext_ref = data.get("external_reference")
        ext_ref = raw_ext_ref if isinstance(raw_ext_ref, str) else None
        currency_id = data.get("currency_id")

        raw_detail = data.get("status_detail")
        status_detail = str(raw_detail).strip() if isinstance(raw_detail, str) else None

        return MercadoPagoPaymentDetails(
            payment_id=payment_id,
            status=payment_status,
            status_detail=status_detail,
            external_reference=ext_ref or None,
            amount_cents=_amount_to_cents(data.get("transaction_amount")),
            currency_id=currency_id if isinstance(currency_id, str) else None,
            paid_at=_parse_iso_datetime(data.get("date_approved")),
            updated_at=_parse_iso_datetime(data.get("date_last_updated")),
        )

    def verify_webhook_signature(
        self,
        headers: Mapping[str, str],
        *,
        data_id: str | None,
    ) -> None:
        verify_mercadopago_signature(
            headers,
            data_id=data_id,
            secret=self._webhook_secret,
        )

    def verify_and_parse_webhook(
        self, raw_body: bytes, headers: Mapping[str, str]
    ) -> PaymentEvent:
        """Compatibilidade com o Protocol PaymentProvider (rota genérica)."""
        raise WebhookPayloadError(
            "Use the dedicated /api/v1/webhooks/mercadopago endpoint for Mercado Pago webhooks"
        )
