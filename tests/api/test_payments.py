"""Testes HTTP de checkout de pagamento, webhooks idempotentes e endpoint dev mock (Etapa 4A)."""

from collections.abc import Callable
import json
from typing import Any
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.order import FulfillmentStatus, Order, PaymentStatus
from app.models.product import ProductVariant
from app.services.payment import compute_mock_signature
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


def _send_mock_webhook(
    client: TestClient,
    payload: dict[str, Any],
    *,
    provider: str = "mock",
    signature: str | None = None,
    include_signature: bool = True,
):
    raw = json.dumps(payload).encode("utf-8")
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if include_signature:
        sig = (
            signature
            if signature is not None
            else compute_mock_signature(raw, settings.payment_webhook_secret.get_secret_value())
        )
        headers["X-Mock-Signature"] = sig
    return client.post(f"/api/v1/webhooks/payments/{provider}", content=raw, headers=headers)


def _create_order_and_checkout(
    db: Session,
    cust: Customer,
    *,
    stock_qty: int | None = 10,
    quantity: int = 2,
) -> tuple[str, str, ProductVariant]:
    address = make_address(db, cust.id)
    variant = make_variant(db, price_cents=5000, stock_qty=stock_qty)
    order_resp = post_order(cust, address, [item(variant, quantity)])
    assert order_resp.status_code == 201, order_resp.text
    order_id = order_resp.json()["id"]

    checkout_resp = cust.client.post(f"/api/v1/orders/{order_id}/checkout")
    assert checkout_resp.status_code == 200, checkout_resp.text
    checkout_body = checkout_resp.json()
    assert checkout_body["provider"] == "mock"
    assert checkout_body["order_id"] == order_id
    assert checkout_body["external_payment_id"] == f"mock_pay_{uuid.UUID(order_id).hex}"
    assert checkout_body["checkout_url"]
    assert checkout_body["pix_qr_code"]
    return order_id, checkout_body["external_payment_id"], variant


# --------------------------------------------------------------------------- #
# Checkout
# --------------------------------------------------------------------------- #


def test_checkout_requires_auth(client: TestClient) -> None:
    resp = client.post(f"/api/v1/orders/{uuid.uuid4()}/checkout")
    assert resp.status_code == 401


def test_checkout_other_customers_order_returns_404(
    db: Session, make_customer: Callable[[], Customer]
) -> None:
    owner, intruder = make_customer(), make_customer()
    address = make_address(db, owner.id)
    variant = make_variant(db)
    order_id = post_order(owner, address, [item(variant)]).json()["id"]

    resp = intruder.client.post(f"/api/v1/orders/{order_id}/checkout")
    assert resp.status_code == 404


def test_checkout_rejects_already_paid_order(
    client: TestClient, db: Session, customer: Customer
) -> None:
    order_id, ext_id, _ = _create_order_and_checkout(db, customer)
    wh = _send_mock_webhook(client, {"external_payment_id": ext_id, "status": "PAID"})
    assert wh.status_code == 200

    again = customer.client.post(f"/api/v1/orders/{order_id}/checkout")
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "order_not_payable"


# --------------------------------------------------------------------------- #
# Webhooks: assinatura, idempotência, transições e estorno de estoque
# --------------------------------------------------------------------------- #


def test_webhook_rejects_missing_or_invalid_signature(
    client: TestClient, db: Session, customer: Customer
) -> None:
    _, ext_id, _ = _create_order_and_checkout(db, customer)
    payload = {"external_payment_id": ext_id, "status": "PAID"}

    missing = _send_mock_webhook(client, payload, include_signature=False)
    assert missing.status_code == 401
    assert missing.json()["detail"]["code"] == "invalid_webhook_signature"

    wrong = _send_mock_webhook(client, payload, signature="0" * 64)
    assert wrong.status_code == 401
    assert wrong.json()["detail"]["code"] == "invalid_webhook_signature"


def test_webhook_unknown_provider_returns_404(client: TestClient) -> None:
    resp = _send_mock_webhook(
        client, {"external_payment_id": "x", "status": "PAID"}, provider="desconhecido"
    )
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "unknown_payment_provider"


def test_webhook_paid_and_duplicate_idempotency(
    client: TestClient, db: Session, customer: Customer
) -> None:
    order_id, ext_id, _ = _create_order_and_checkout(db, customer)

    first = _send_mock_webhook(
        client, {"external_payment_id": ext_id, "status": "PAID", "event_id": "evt-1"}
    )
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "processed"
    assert first.json()["payment_status"] == "PAID"
    assert first.json()["fulfillment_status"] == "PAID_IN_PRODUCTION"

    order = customer.client.get(f"/api/v1/orders/{order_id}").json()
    assert order["payment_status"] == "PAID"
    assert order["fulfillment_status"] == "PAID_IN_PRODUCTION"
    assert order["paid_at"] is not None
    original_paid_at = order["paid_at"]

    # Webhook duplicado: idempotente, sem erro 500 e preserva paid_at.
    dup = _send_mock_webhook(
        client, {"external_payment_id": ext_id, "status": "PAID", "event_id": "evt-1"}
    )
    assert dup.status_code == 200, dup.text
    assert dup.json()["status"] == "ignored"
    assert dup.json()["reason"] == "already_processed"

    after_dup = customer.client.get(f"/api/v1/orders/{order_id}").json()
    assert after_dup["paid_at"] == original_paid_at


def test_webhook_failed_restores_stock_once_and_keeps_null_stock(
    client: TestClient, db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    tracked = make_variant(db, stock_qty=5)
    made_to_order = make_variant(db, stock_qty=None)

    order_resp = post_order(
        customer, address, [item(tracked, 3), item(made_to_order, 2)]
    )
    assert order_resp.status_code == 201
    # O rascunho não reserva estoque.
    assert stock_of(db, tracked) == 5
    assert stock_of(db, made_to_order) is None

    order_id = order_resp.json()["id"]
    ext_id = customer.client.post(f"/api/v1/orders/{order_id}/checkout").json()[
        "external_payment_id"
    ]
    assert stock_of(db, tracked) == 2

    first = _send_mock_webhook(client, {"external_payment_id": ext_id, "status": "FAILED"})
    assert first.status_code == 200
    assert first.json()["status"] == "processed"
    assert first.json()["payment_status"] == "FAILED"
    assert stock_of(db, tracked) == 5
    assert stock_of(db, made_to_order) is None

    # Duplicado não devolve estoque novamente.
    dup = _send_mock_webhook(client, {"external_payment_id": ext_id, "status": "FAILED"})
    assert dup.status_code == 200
    assert dup.json()["status"] == "ignored"
    assert stock_of(db, tracked) == 5

    # Transição inválida FAILED -> REFUNDED também não devolve estoque novamente.
    invalid = _send_mock_webhook(client, {"external_payment_id": ext_id, "status": "REFUNDED"})
    assert invalid.status_code == 200
    assert invalid.json()["status"] == "ignored"
    assert invalid.json()["reason"] == "invalid_transition"
    assert stock_of(db, tracked) == 5


def test_webhook_refunded_restores_stock_once_and_ignores_regressive_transitions(
    client: TestClient, db: Session, customer: Customer
) -> None:
    order_id, ext_id, variant = _create_order_and_checkout(
        db, customer, stock_qty=10, quantity=4
    )
    assert stock_of(db, variant) == 6

    assert _send_mock_webhook(
        client, {"external_payment_id": ext_id, "status": "PAID"}
    ).status_code == 200
    assert stock_of(db, variant) == 6

    # Transição regressiva PAID -> FAILED é ignorada.
    regressive = _send_mock_webhook(
        client, {"external_payment_id": ext_id, "status": "FAILED"}
    )
    assert regressive.status_code == 200
    assert regressive.json()["status"] == "ignored"
    assert regressive.json()["reason"] == "invalid_transition"
    assert stock_of(db, variant) == 6

    # PAID -> REFUNDED devolve estoque uma única vez.
    refund = _send_mock_webhook(
        client, {"external_payment_id": ext_id, "status": "REFUNDED"}
    )
    assert refund.status_code == 200
    assert refund.json()["status"] == "processed"
    assert refund.json()["payment_status"] == "REFUNDED"
    assert stock_of(db, variant) == 10

    # Duplicado não devolve de novo.
    dup = _send_mock_webhook(
        client, {"external_payment_id": ext_id, "status": "REFUNDED"}
    )
    assert dup.status_code == 200
    assert dup.json()["status"] == "ignored"
    assert stock_of(db, variant) == 10

    db.expire_all()
    order = db.get(Order, uuid.UUID(order_id))
    assert order is not None
    assert order.payment_status == PaymentStatus.REFUNDED
    assert order.fulfillment_status == FulfillmentStatus.PAID_IN_PRODUCTION


def test_webhook_isolates_payment_provider(
    client: TestClient, db: Session, customer: Customer
) -> None:
    order_id, ext_id, _ = _create_order_and_checkout(db, customer)
    order = db.get(Order, uuid.UUID(order_id))
    assert order is not None
    order.payment_provider = "other_provider"
    db.commit()

    resp = _send_mock_webhook(client, {"external_payment_id": ext_id, "status": "PAID"})
    assert resp.status_code == 404

    order.payment_provider = None
    db.commit()

    resp_null = _send_mock_webhook(client, {"external_payment_id": ext_id, "status": "PAID"})
    assert resp_null.status_code == 404


# --------------------------------------------------------------------------- #
# Endpoint de simulação local (/api/v1/dev/mock-payments/{order_id}/approve)
# --------------------------------------------------------------------------- #


def test_dev_mock_approve_marks_order_paid(
    client: TestClient, db: Session, customer: Customer
) -> None:
    order_id, _, _ = _create_order_and_checkout(db, customer)

    resp = client.post(f"/api/v1/dev/mock-payments/{order_id}/approve")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "processed"
    assert resp.json()["payment_status"] == "PAID"
    assert resp.json()["fulfillment_status"] == "PAID_IN_PRODUCTION"


def test_dev_mock_approve_requires_checkout_first(
    client: TestClient, db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db)
    order_id = post_order(customer, address, [item(variant)]).json()["id"]

    resp = client.post(f"/api/v1/dev/mock-payments/{order_id}/approve")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "checkout_not_initialized"


def test_dev_mock_approve_blocked_in_production(
    client: TestClient,
    db: Session,
    customer: Customer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order_id, _, _ = _create_order_and_checkout(db, customer)
    monkeypatch.setattr(settings, "environment", "production")

    resp = client.post(
        f"/api/v1/dev/mock-payments/{order_id}/approve",
        headers={"Origin": str(client.base_url)},
    )
    assert resp.status_code == 404
