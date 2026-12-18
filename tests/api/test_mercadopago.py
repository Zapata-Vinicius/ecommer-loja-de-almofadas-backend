"""Integração HTTP do Checkout Pro com PostgreSQL e respostas simuladas do provedor."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import hashlib
import hmac
import logging
from threading import Barrier
from typing import Any
import uuid

from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.address import Address
from app.models.idempotency_key import IdempotencyKey
from app.models.order import Order
from app.models.product import ProductVariant
from tests.api.test_orders import (  # noqa: F401
    Customer,
    customer,
    item,
    make_address,
    make_customer,
    make_variant,
    post_order,
    stock_of,
    storage,
)

SECRET = "mp-webhook-secret-for-tests-1234567890"
TOKEN = "TEST-mp-access-token-123456"
FRONTEND_URL = "https://loja.example.com"
BACKEND_URL = "https://api.example.com"
PREFERENCE_ROUTE = "/api/v1/payments/mercadopago/preference"
WEBHOOK_ROUTE = "/api/v1/webhooks/mercadopago"


class MercadoPagoAPI:
    def __init__(self) -> None:
        self.preferences: list[dict[str, Any]] = []
        self.preference_details: dict[str, dict[str, Any]] = {}
        self.payments: dict[str, tuple[int, dict[str, Any]]] = {}
        self.requested_payments: list[str] = []
        self.preference_barrier: Barrier | None = None
        self.preference_response: Any = None

    async def request(self, method, url, *, headers, json):
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        assert url.startswith("https://api.mercadopago.com/")
        if method == "POST" and url.endswith("/checkout/preferences"):
            self.preferences.append(json)
            preference_id = f"pref-{uuid.uuid4()}"
            barrier = self.preference_barrier
            if barrier:
                barrier.wait(timeout=5)
            payload = self.preference_response
            if payload is None:
                payload = {
                    "id": preference_id,
                    "init_point": f"https://www.mercadopago.com.br/{preference_id}",
                    "sandbox_init_point": f"https://sandbox.mercadopago.com.br/{preference_id}",
                }
                self.preference_details[preference_id] = {**json, **payload}
            return httpx.Response(201, json=payload)
        if method == "GET" and "/checkout/preferences/" in url:
            preference_id = url.rsplit("/", 1)[1]
            return httpx.Response(200, json=self.preference_details[preference_id])
        assert method == "GET" and "/v1/payments/" in url
        payment_id = url.rsplit("/", 1)[1]
        self.requested_payments.append(payment_id)
        status, payload = self.payments.get(payment_id, (404, {"message": "not found"}))
        return httpx.Response(status, json=payload)

    def payment(self, payment_id: str, order: dict, status: str, **overrides: Any) -> None:
        self.payments[payment_id] = (200, {
            "id": int(payment_id),
            "status": status,
            "external_reference": order["id"],
            "transaction_amount": str(Decimal(order["total_cents"]).scaleb(-2)),
            "currency_id": "BRL",
            **overrides,
        })


@pytest.fixture
def mp(monkeypatch: pytest.MonkeyPatch) -> MercadoPagoAPI:
    monkeypatch.setattr(settings, "mercadopago_access_token", SecretStr(TOKEN))
    monkeypatch.setattr(settings, "mercadopago_env", "sandbox")
    monkeypatch.setattr(settings, "payment_webhook_secret", SecretStr(SECRET))
    monkeypatch.setattr(settings, "frontend_url", FRONTEND_URL)
    monkeypatch.setattr(settings, "backend_public_url", BACKEND_URL)

    api = MercadoPagoAPI()

    async def request(client, method, url, **kwargs):
        return await api.request(method, url, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "request", request)
    return api


def _headers(payment_id: str | None, *, request_id: str | None = "req-mp-001") -> dict[str, str]:
    timestamp = "1742505638683"
    manifest = ""
    if payment_id is not None:
        manifest += f"id:{payment_id};"
    if request_id is not None:
        manifest += f"request-id:{request_id};"
    manifest += f"ts:{timestamp};"
    digest = hmac.digest(SECRET.encode(), manifest.encode(), hashlib.sha256).hex()
    headers = {"x-signature": f"ts={timestamp}, v1={digest}"}
    if request_id is not None:
        headers["x-request-id"] = request_id
    return headers


def _notify(client: TestClient, payment_id: str) -> httpx.Response:
    return client.post(
        WEBHOOK_ROUTE,
        params={"data.id": payment_id, "type": "payment"},
        json={"type": "payment", "data": {"id": payment_id}},
        headers=_headers(payment_id),
    )


def _order(
    db: Session,
    customer: Customer,
    *,
    stock_qty: int | None = 10,
) -> tuple[dict, ProductVariant]:
    address = make_address(db, customer.id)
    variant = make_variant(db, price_cents=4999, stock_qty=stock_qty)
    created = post_order(customer, address, [item(variant, 2)])
    assert created.status_code == 201, created.text
    return created.json(), variant


def _preference(customer: Customer, order: dict) -> dict:
    response = customer.client.post(PREFERENCE_ROUTE, json={"order_id": order["id"]})
    assert response.status_code == 200, response.text
    return response.json()


def _model(db: Session, order: dict) -> Order:
    db.expire_all()
    model = db.get(Order, uuid.UUID(order["id"]))
    assert model is not None
    return model


def test_preference_requires_auth(client: TestClient) -> None:
    response = client.post(PREFERENCE_ROUTE, json={"order_id": str(uuid.uuid4())})
    assert response.status_code == 401


def test_preference_requires_order_owner(db, make_customer, mp) -> None:
    owner, other = make_customer(), make_customer()
    order, _ = _order(db, owner)
    response = other.client.post(PREFERENCE_ROUTE, json={"order_id": order["id"]})
    assert response.status_code == 404
    assert mp.preferences == []


@pytest.mark.parametrize(
    ("environment", "checkout_host"),
    [("sandbox", "sandbox.mercadopago.com.br"), ("production", "www.mercadopago.com.br")],
)
def test_preference_sends_exact_amount_and_shipping(
    db, customer, mp, monkeypatch, environment, checkout_host
) -> None:
    monkeypatch.setattr(settings, "mercadopago_env", environment)
    order, _ = _order(db, customer)
    preference = _preference(customer, order)
    assert preference["environment"] == environment
    assert preference["checkout_url"].startswith(f"https://{checkout_host}/")

    payload, = mp.preferences
    assert payload["external_reference"] == order["id"]
    assert "shipments" not in payload
    assert order["shipping_cents"] > 0
    assert payload["items"][-1] == {
        "title": "Frete",
        "quantity": 1,
        "unit_price": order["shipping_cents"] / 100,
        "currency_id": "BRL",
    }
    sent_cents = sum(
        int(Decimal(str(line["unit_price"])).scaleb(2)) * line["quantity"]
        for line in payload["items"]
    )
    assert sent_cents == order["total_cents"]
    assert payload["back_urls"] == {
        status: f"{FRONTEND_URL}/checkout/{path}?order_id={order['id']}"
        for status, path in (("success", "sucesso"), ("pending", "pendente"), ("failure", "erro"))
    }
    assert payload["auto_return"] == "approved"
    assert payload["notification_url"] == f"{BACKEND_URL}{WEBHOOK_ROUTE}"
    model = _model(db, order)
    assert model.mp_preference_id == preference["preference_id"]
    assert model.mp_checkout_url == preference["checkout_url"]


@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        ("https://outra.example.com:443", "https://outra.example.com"),
        ("http://localhost:3001", "http://localhost:3001"),
        ("http://testserver", FRONTEND_URL),
    ],
)
def test_checkout_return_origin(db, customer, mp, monkeypatch, origin, expected) -> None:
    monkeypatch.setattr(settings, "cors_origins", ["https://outra.example.com/"])
    order, _ = _order(db, customer)
    response = customer.client.post(
        PREFERENCE_ROUTE, json={"order_id": order["id"]}, headers={"Origin": origin}
    )
    assert response.status_code == 200, response.text
    assert _preference(customer, order) == response.json()
    payload, = mp.preferences
    assert payload["back_urls"] == {
        status: f"{expected}/checkout/{path}?order_id={order['id']}"
        for status, path in (("success", "sucesso"), ("pending", "pendente"), ("failure", "erro"))
    }
    assert payload.get("auto_return") == ("approved" if expected.startswith("https://") else None)
    assert payload["notification_url"] == f"{BACKEND_URL}{WEBHOOK_ROUTE}"


def test_local_sandbox_omits_notification_url(db, customer, mp, monkeypatch, caplog) -> None:
    monkeypatch.setattr(settings, "frontend_url", "http://localhost:3001")
    monkeypatch.setattr(settings, "backend_public_url", "http://localhost:8000")
    order, _ = _order(db, customer)
    _preference(customer, order)
    payload, = mp.preferences
    assert "auto_return" not in payload
    assert "notification_url" not in payload
    assert "no public notification URL" in caplog.text


def test_preference_handles_unexpected_response_shape(db, customer, mp) -> None:
    mp.preference_response = []
    order, _ = _order(db, customer)
    response = customer.client.post(PREFERENCE_ROUTE, json={"order_id": order["id"]})
    assert response.status_code == 503
    assert _model(db, order).mp_preference_id is None


def test_legacy_preference_recovers_url_without_recreating_checkout(db, customer, mp) -> None:
    order, _ = _order(db, customer)
    preference = _preference(customer, order)
    _model(db, order).mp_checkout_url = None
    db.commit()
    assert _preference(customer, order) == preference
    assert len(mp.preferences) == 1


def test_generic_checkout_reuses_mercadopago_preference(db, customer, mp, monkeypatch) -> None:
    monkeypatch.setattr(settings, "payment_provider", "mercadopago")
    order, _ = _order(db, customer)
    checkout = customer.client.post(f"/api/v1/orders/{order['id']}/checkout")
    assert checkout.status_code == 200, checkout.text
    preference = _preference(customer, order)
    assert checkout.json()["checkout_url"] == preference["checkout_url"]
    assert checkout.json()["external_payment_id"] == preference["preference_id"]
    assert len(mp.preferences) == 1


def test_concurrent_preference_responses_use_persisted_winner(db, customer, mp) -> None:
    order, _ = _order(db, customer)
    mp.preference_barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(_preference, customer, order)
        second = executor.submit(_preference, customer, order)
        assert first.result(timeout=10) == second.result(timeout=10)
    assert _model(db, order).mp_preference_id == first.result()["preference_id"]


def test_pending_checkout_survives_cancel_request_and_new_order(db, customer, mp) -> None:
    order, variant = _order(db, customer)
    preference = _preference(customer, order)
    mp.payment("120", order, "pending")
    assert _notify(customer.client, "120").json()["payment_status"] == "PENDING"
    assert customer.client.get("/api/v1/orders").json()["items"][0]["id"] == order["id"]

    cancellation = customer.client.delete(f"/api/v1/orders/{order['id']}")
    assert cancellation.status_code == 409
    assert cancellation.json()["detail"]["code"] == "order_not_deletable"
    address = db.scalar(select(Address).where(Address.user_id == customer.id))
    assert address is not None
    assert post_order(customer, address, [item(variant, 1)]).status_code == 201
    assert _preference(customer, order) == preference

    mp.payment("120", order, "approved")
    approved = _notify(customer.client, "120")
    assert approved.json()["payment_status"] == "PAID"
    assert approved.json()["fulfillment_status"] == "PAID_IN_PRODUCTION"
    assert stock_of(db, variant) == 8
    assert _notify(customer.client, "120").json()["reason"] == "already_processed"


def test_concurrent_preferences_reserve_the_last_unit_only_once(db, make_customer, mp) -> None:
    first, second = make_customer(), make_customer()
    variant = make_variant(db, stock_qty=1)
    drafts = [
        post_order(buyer, make_address(db, buyer.id), [item(variant, 1)]).json()
        for buyer in (first, second)
    ]
    mp.preference_barrier = Barrier(2, timeout=5)
    with ThreadPoolExecutor(max_workers=2) as executor:
        attempts = [
            executor.submit(buyer.client.post, PREFERENCE_ROUTE, json={"order_id": order["id"]})
            for buyer, order in zip((first, second), drafts)
        ]
        results = [attempt.result(timeout=10) for attempt in attempts]

    assert sorted(response.status_code for response in results) == [200, 409]
    winner = next(index for index, response in enumerate(results) if response.status_code == 200)
    paid_order = drafts[winner]
    blocked_order = drafts[1 - winner]
    rejected = results[1 - winner]
    assert rejected.json()["detail"]["code"] == "insufficient_stock"
    assert _model(db, blocked_order).mp_preference_id is None
    assert stock_of(db, variant) == 0

    mp.payment("121", paid_order, "approved")
    assert _notify(first.client, "121").json()["fulfillment_status"] == "PAID_IN_PRODUCTION"
    assert stock_of(db, variant) == 0


def test_late_approval_without_stock_is_recorded_and_held(db, customer, mp) -> None:
    old_order, variant = _order(db, customer, stock_qty=2)
    _preference(customer, old_order)
    mp.payment("122", old_order, "cancelled")
    assert _notify(customer.client, "122").json()["payment_status"] == "FAILED"

    address = db.scalar(select(Address).where(Address.user_id == customer.id))
    assert address is not None
    new_order = post_order(customer, address, [item(variant, 2)]).json()
    _preference(customer, new_order)
    assert stock_of(db, variant) == 0

    mp.payment("123", old_order, "approved")
    result = _notify(customer.client, "123")
    assert result.json()["payment_status"] == "PAID"
    assert result.json()["fulfillment_status"] == "ERROR"
    message = _model(db, old_order).email_deliveries[0].payload["message"]
    for field in ("html", "text"):
        assert "analisando o pedido" in message[field]
        assert "entrou em produção" not in message[field]
    assert _model(db, old_order).mp_payment_id == "123"
    assert _model(db, old_order).items[0].reserved_stock_qty == 0
    assert _notify(customer.client, "123").json()["reason"] == "already_processed"
    assert stock_of(db, variant) == 0


def test_rejected_order_remains_payable_and_reuses_preference(db, customer, mp) -> None:
    order, variant = _order(db, customer)
    preference = _preference(customer, order)
    mp.payment("101", order, "rejected")

    rejected = _notify(customer.client, "101")
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["payment_status"] == "PENDING"
    assert stock_of(db, variant) == 8
    assert _model(db, order).mp_payment_id is None
    assert _preference(customer, order) == preference
    assert len(mp.preferences) == 1

    mp.payment("102", order, "approved")
    assert _notify(customer.client, "102").json()["payment_status"] == "PAID"
    assert stock_of(db, variant) == 8
    response = customer.client.post(PREFERENCE_ROUTE, json={"order_id": order["id"]})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "order_not_payable"


def test_late_events_keep_winning_payment_and_refund_only_winner(
    db, customer, mp, caplog
) -> None:
    order, variant = _order(db, customer)
    _preference(customer, order)
    mp.payment("201", order, "approved")
    approved = _notify(customer.client, "201")
    assert approved.json()["fulfillment_status"] == "PAID_IN_PRODUCTION"
    original_paid_at = _model(db, order).paid_at
    assert _notify(customer.client, "201").json()["reason"] == "already_processed"
    assert _model(db, order).paid_at == original_paid_at

    mp.payment("202", order, "in_process")
    late = _notify(customer.client, "202")
    assert late.json()["payment_status"] == "PAID"
    assert _model(db, order).mp_payment_id == "201"

    mp.payment("202", order, "approved")
    duplicate = _notify(customer.client, "202")
    assert duplicate.status_code == 200
    assert duplicate.json()["reason"] == "duplicate_payment_alert"
    alert, = [record for record in caplog.records if record.levelno == logging.CRITICAL]
    assert alert.winning_payment_id == "201"
    assert alert.mp_payment_id == "202"
    assert _model(db, order).mp_payment_id == "201"

    mp.payment("202", order, "refunded")
    assert _notify(customer.client, "202").json()["reason"] == "refund_payment_mismatch"
    assert stock_of(db, variant) == 8
    assert _model(db, order).mp_payment_id == "201"
    mp.payment("201", order, "refunded")

    start = Barrier(2)
    def refund():
        start.wait(timeout=5)
        return _notify(customer.client, "201")

    with ThreadPoolExecutor(max_workers=2) as executor:
        refunds = [executor.submit(refund) for _ in range(2)]
        results = [pending.result(timeout=10) for pending in refunds]
    assert all(response.status_code == 200 for response in results)
    assert {response.json()["status"] for response in results} == {"processed", "ignored"}
    assert stock_of(db, variant) == 10
    model = _model(db, order)
    assert model.payment_status.value == "REFUNDED"
    assert model.items[0].reserved_stock_qty == 0
    key = db.scalar(select(IdempotencyKey).where(IdempotencyKey.key == "webhook:mercadopago:201:refunded"))
    assert key is not None and key.order_id == model.id


def test_refund_does_not_create_stock_for_item_made_to_order(db, customer, mp) -> None:
    order, variant = _order(db, customer, stock_qty=None)
    _preference(customer, order)
    assert _model(db, order).items[0].reserved_stock_qty == 0
    variant.stock_qty = 3
    db.commit()
    mp.payment("301", order, "approved")
    assert _notify(customer.client, "301").json()["payment_status"] == "PAID"
    mp.payment("301", order, "charged_back")
    assert _notify(customer.client, "301").json()["payment_status"] == "REFUNDED"
    assert stock_of(db, variant) == 3


def test_cancellation_releases_existing_reservation_once(db, customer, mp) -> None:
    order, variant = _order(db, customer)
    _preference(customer, order)
    mp.payment("302", order, "cancelled")
    assert _notify(customer.client, "302").json()["payment_status"] == "FAILED"
    assert stock_of(db, variant) == 10
    assert _notify(customer.client, "302").json()["reason"] == "already_processed"
    assert stock_of(db, variant) == 10


def test_partial_refund_warns_and_keeps_payment_approved(db, customer, mp, caplog) -> None:
    order, _ = _order(db, customer)
    _preference(customer, order)
    mp.payment("490", order, "approved", transaction_amount_refunded="1.25")
    assert _notify(customer.client, "490").json()["payment_status"] == "PAID"
    assert any(
        record.levelname == "WARNING"
        and getattr(record, "event", None) == "mp_partial_refund"
        and record.mp_payment_id == "490"
        for record in caplog.records
    )


def test_payment_uses_transaction_amount_with_exact_centavos(db, customer, mp) -> None:
    order, _ = _order(db, customer)
    _preference(customer, order)
    total = Decimal(order["total_cents"]).scaleb(-2)
    mp.payment("401", order, "approved", transaction_amount=str(total - Decimal("0.01")))
    assert _notify(customer.client, "401").json()["reason"] == "amount_mismatch"
    assert _model(db, order).payment_status.value == "PENDING"
    mp.payment("401", order, "approved", transaction_details={"total_paid_amount": str(total + 30)})
    assert _notify(customer.client, "401").json()["payment_status"] == "PAID"


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "1.001"])
def test_invalid_transaction_amount_is_provider_error(client, mp, amount) -> None:
    mp.payment("402", {"id": str(uuid.uuid4()), "total_cents": 100}, "approved", transaction_amount=amount)
    assert _notify(client, "402").status_code == 502


def test_currency_and_preference_are_required(db, customer, mp) -> None:
    order, _ = _order(db, customer)
    mp.payment("403", order, "approved")
    assert _notify(customer.client, "403").json()["reason"] == "mercadopago_preference_missing"
    _preference(customer, order)
    mp.payment("403", order, "approved", currency_id="USD")
    assert _notify(customer.client, "403").json()["reason"] == "currency_mismatch"
    assert _model(db, order).payment_status.value == "PENDING"


@pytest.mark.parametrize("signature", [None, "0" * 64, "é" * 64])
def test_missing_or_invalid_digest_is_unauthorized(client, mp, signature) -> None:
    headers = [(b"x-signature", f"ts=1742505638683, v1={signature}".encode("latin-1"))] if signature else []
    response = client.post(WEBHOOK_ROUTE, params={"data.id": "501", "type": "payment"}, headers=headers)
    assert response.status_code == 401
    assert mp.requested_payments == []


def test_hmac_preserves_case_and_omits_absent_manifest_fields(client, mp) -> None:
    payment_id = "MO-ABC123"
    response = client.post(
        WEBHOOK_ROUTE,
        params={"data.id": payment_id, "type": "merchant_order"},
        headers=_headers(payment_id, request_id=None),
    )
    assert response.status_code == 200
    assert response.json()["reason"] == "non_payment_notification"
    response = client.post(WEBHOOK_ROUTE, headers=_headers(None, request_id=None))
    assert response.status_code == 200
    assert mp.requested_payments == []


def test_payment_id_must_be_signed_in_query_and_match_body(client, mp) -> None:
    mismatched = client.post(
        WEBHOOK_ROUTE,
        params={"data.id": "502", "type": "payment"},
        json={"data": {"id": "503"}},
        headers=_headers("502"),
    )
    assert mismatched.status_code == 400
    missing = client.post(
        WEBHOOK_ROUTE,
        json={"type": "payment", "data": {"id": "502"}},
        headers=_headers(None),
    )
    assert missing.status_code == 400
    assert mp.requested_payments == []


@pytest.mark.parametrize("secret", ["", "dev-mock-webhook-secret"])
def test_webhook_rejects_unconfigured_secret(client, mp, monkeypatch, secret) -> None:
    monkeypatch.setattr(settings, "payment_webhook_secret", SecretStr(secret))
    assert _notify(client, "504").status_code == 401
    assert mp.requested_payments == []


def test_invalid_order_uuid_and_missing_simulated_payment_are_acknowledged(client, mp) -> None:
    mp.payment("601", {"id": "invalid-uuid", "total_cents": 100}, "approved")
    invalid = _notify(client, "601")
    assert invalid.status_code == 200
    assert invalid.json()["reason"] == "invalid_external_reference"
    simulation = _notify(client, "602")
    assert simulation.status_code == 200
    assert simulation.json()["reason"] == "ignored_payment_not_found"
    assert mp.requested_payments == ["601", "602"]


@pytest.mark.parametrize(("upstream_status", "expected"), [(401, 502), (429, 503), (500, 503)])
def test_provider_http_errors_do_not_log_response_body(client, mp, caplog, upstream_status, expected) -> None:
    mp.payments["603"] = (upstream_status, {"unexpected": "secret-response-body"})
    assert _notify(client, "603").status_code == expected
    assert "secret-response-body" not in caplog.text


def test_customer_cannot_create_order_with_webhook_key(db, customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db)
    response = post_order(
        customer, address, [item(variant)],
        headers={"Idempotency-Key": "webhook:mercadopago:701:approved"},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_idempotency_key"


def test_payment_unique_violation_is_not_replied_as_duplicate(db, make_customer, mp) -> None:
    first, second = make_customer(), make_customer()
    order_a, _ = _order(db, first)
    order_b, variant_b = _order(db, second)
    _preference(first, order_a)
    _preference(second, order_b)
    mp.payment("702", order_a, "approved")
    assert _notify(first.client, "702").json()["payment_status"] == "PAID"

    mp.payment("702", order_b, "approved")
    with pytest.raises(IntegrityError) as caught:
        _notify(second.client, "702")
    assert caught.value.orig.diag.constraint_name in {
        "uq_orders_mp_payment_id",
        "uq_orders_external_payment_id",
        "uq_orders_payment_provider_external_payment_id",
    }
    model = _model(db, order_b)
    assert model.mp_payment_id is None
    assert model.payment_status.value == "PENDING"
    assert stock_of(db, variant_b) == 8
