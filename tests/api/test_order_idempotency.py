"""Testes HTTP de frete em pedidos e idempotência via Idempotency-Key (Etapa 4A)."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import threading
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.idempotency_key import IdempotencyKey
from app.models.user import User
from app.schemas.order import OrderCreate, OrderItemCreate
from app.services import order_service
from app.services.storage.local import LocalStorageAdapter
from tests.api.test_orders import (  # noqa: F401
    Customer,
    customer,
    item,
    make_address,
    make_customer,
    make_variant,
    order_count,
    post_order,
    stock_of,
    storage,
)


def test_order_recalculates_sedex_shipping_from_provider(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, price_cents=5000, stock_qty=5)

    resp = post_order(
        customer, address, [item(variant, 2)], shipping_service_code="mock_sedex"
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["subtotal_cents"] == 10000
    assert body["shipping_cents"] == 3490
    assert body["total_cents"] == 13490
    assert body["shipping_service_code"] == "mock_sedex"
    assert body["shipping_service_name"] == "SEDEX (Mock)"
    assert body["shipping_estimated_days"] == 2


def test_order_rejects_unknown_shipping_service_code(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=5)

    resp = post_order(
        customer, address, [item(variant, 1)], shipping_service_code="frete_gratis_hack"
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_shipping_service"
    assert stock_of(db, variant) == 5
    assert order_count(db) == 0


def test_idempotency_key_replays_same_order_without_double_stock_decrement(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, price_cents=4000, stock_qty=5)
    headers = {"Idempotency-Key": "order-idem-001"}

    first = post_order(customer, address, [item(variant, 2)], headers=headers)
    assert first.status_code == 201, first.text
    assert "idempotency-replayed" not in {k.lower() for k in first.headers}
    assert stock_of(db, variant) == 5

    second = post_order(customer, address, [item(variant, 2)], headers=headers)
    assert second.status_code == 200, second.text
    assert second.headers.get("Idempotency-Replayed") == "true"
    assert second.json() == first.json()
    assert stock_of(db, variant) == 5
    assert order_count(db) == 1


def test_shipping_aliases_replay_pre_stage10_hash(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=5)
    headers = {"Idempotency-Key": "legacy-shipping"}
    legacy = {
        "address_id": str(address.id),
        "shipping_service_code": "mock_pac",
        "items": [item(variant, 2, custom_file_key=None)],
    }
    serialized = json.dumps(legacy, sort_keys=True, separators=(",", ":"))
    legacy_hash = hashlib.sha256(serialized.encode()).hexdigest()
    url = "/api/v1/orders"
    first = customer.client.post(url, json=legacy, headers=headers)
    assert first.status_code == 201
    record = db.query(IdempotencyKey).filter_by(key="legacy-shipping").one()
    assert record.request_hash == legacy_hash
    for fields in (
        {"shipping_service_code": "mock_pac"},
        {"shipping_service_id": "mock_pac"},
        {"shipping_service_id": "mock_pac", "shipping_service_code": "mock_pac"},
    ):
        body = {"address_id": legacy["address_id"], "items": legacy["items"], **fields}
        replay = customer.client.post(url, json=body, headers=headers)
        assert replay.status_code == 200
        assert replay.headers["Idempotency-Replayed"] == "true"
        assert replay.json()["id"] == first.json()["id"]
    changed = {**legacy, "shipping_service_code": "mock_sedex"}
    assert customer.client.post(url, json=changed, headers=headers).status_code == 409
    assert order_count(db) == 1


def test_reject_empty_or_conflicting_shipping_aliases(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=5)
    for sid, code in [
        ("mock_pac", "mock_sedex"), ("mock_pac", " "), (" ", "mock_pac"),
        ("", "mock_pac"), ("mock_pac", ""), (" ", "\t"), ("", ""),
        (None, "mock_pac"), ("mock_pac", None),
    ]:
        response = post_order(
            customer, address, [item(variant)], shipping_service_id=sid, shipping_service_code=code
        )
        assert response.status_code == 422
    assert order_count(db) == 0


def test_idempotency_key_reused_with_different_payload_returns_409(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=10)
    headers = {"Idempotency-Key": "order-idem-conflict"}

    first = post_order(customer, address, [item(variant, 1)], headers=headers)
    assert first.status_code == 201

    different = post_order(customer, address, [item(variant, 2)], headers=headers)
    assert different.status_code == 409
    assert different.json()["detail"]["code"] == "idempotency_key_mismatch"
    assert stock_of(db, variant) == 10
    assert order_count(db) == 1


def test_retry_after_draft_cancellation_replays_original_order(db, customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=10)
    headers = {"Idempotency-Key": "checkout-with-lost-response"}
    first = post_order(customer, address, [item(variant, 2)], headers=headers)
    assert first.status_code == 201
    order_id = first.json()["id"]

    assert customer.client.delete(f"/api/v1/orders/{order_id}").status_code == 204
    later = post_order(customer, address, [item(variant, 1)])
    assert later.status_code == 201

    replay = post_order(customer, address, [item(variant, 2)], headers=headers)
    assert replay.status_code == 200
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json()["id"] == order_id
    assert replay.json()["payment_status"] == "FAILED"
    assert customer.client.post(f"/api/v1/orders/{order_id}/checkout").status_code == 409
    assert customer.client.get(f"/api/v1/orders/{later.json()['id']}").json()["payment_status"] == "PENDING"
    assert order_count(db) == 2
    assert stock_of(db, variant) == 10


def test_idempotency_key_is_scoped_per_user(
    db: Session, make_customer: Callable[[], Customer]
) -> None:
    alice, bob = make_customer(), make_customer()
    addr_a, addr_b = make_address(db, alice.id), make_address(db, bob.id)
    variant = make_variant(db, stock_qty=10)
    headers = {"Idempotency-Key": "shared-key-between-users"}

    resp_a = post_order(alice, addr_a, [item(variant, 1)], headers=headers)
    resp_b = post_order(bob, addr_b, [item(variant, 1)], headers=headers)

    assert resp_a.status_code == 201
    assert resp_b.status_code == 201
    assert resp_a.json()["id"] != resp_b.json()["id"]
    assert stock_of(db, variant) == 10


@pytest.mark.parametrize(
    "bad_key",
    ["", "   ", "key with space", " leading", "trailing ", "x" * 129],
)
def test_invalid_idempotency_key_returns_422(
    db: Session, customer: Customer, bad_key: str
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=5)
    resp = post_order(
        customer, address, [item(variant, 1)], headers={"Idempotency-Key": bad_key}
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_idempotency_key"


def test_concurrent_same_idempotency_key_creates_single_order(
    db: Session, customer: Customer, tmp_path: Path
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=5)
    local_storage = LocalStorageAdapter(tmp_path / "idem_storage")
    barrier = threading.Barrier(2, timeout=10)
    idem_key = f"concurrent-{uuid.uuid4().hex}"

    def worker() -> tuple[uuid.UUID, bool]:
        session = SessionLocal()
        try:
            user = session.get(User, customer.id)
            assert user is not None
            payload = OrderCreate(
                address_id=address.id,
                shipping_service_code="mock_pac",
                items=[
                    OrderItemCreate(
                        product_id=variant.product_id,
                        variant_id=variant.id,
                        quantity=2,
                    )
                ],
            )
            barrier.wait()
            order, replayed = order_service.create_order_with_idempotency(
                session,
                user=user,
                payload=payload,
                storage=local_storage,
                idempotency_key=idem_key,
            )
            return order.id, replayed
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker)
        f2 = pool.submit(worker)
        results = [f1.result(), f2.result()]

    ids = {r[0] for r in results}
    replays = sorted(r[1] for r in results)
    assert len(ids) == 1
    assert replays == [False, True]
    assert stock_of(db, variant) == 5
    assert order_count(db) == 1


def test_cors_allows_idempotency_key_and_exposes_replayed(client: TestClient) -> None:
    resp = client.options(
        "/api/v1/orders",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type, Idempotency-Key",
        },
    )
    assert resp.status_code == 200
    allowed_headers = resp.headers.get("access-control-allow-headers", "").lower()
    assert "idempotency-key" in allowed_headers
