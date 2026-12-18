"""Testes de concorrência e integridade de banco do order_service (Etapa 3A)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
import threading
import uuid

from fastapi import HTTPException
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.address import Address
from app.models.order import Order
from app.models.product import PrintMode, Product, ProductType, ProductVariant
from app.models.user import User, UserRole
from app.schemas.order import OrderCreate, OrderItemCreate
from app.services import order_service, payment_service
from app.services.payment.mock import MockPaymentProvider
from app.services.storage.local import LocalStorageAdapter


def _seed_customer_and_address(db: Session, suffix: str) -> tuple[uuid.UUID, uuid.UUID]:
    user = User(
        name=f"Cliente Concorrencia {suffix}",
        email=f"conc.{suffix}.{uuid.uuid4().hex[:8]}@example.com",
        password_hash="not-used-in-service-test",
        cpf_cnpj=f"{uuid.uuid4().int % 10**11:011d}",
        phone="11999990000",
        role=UserRole.CUSTOMER,
        email_verified_at=datetime.now(UTC),
    )
    db.add(user)
    db.flush()

    address = Address(
        user_id=user.id,
        zip_code="01001-000",
        street="Rua Concorrencia",
        number="42",
        complement=None,
        neighborhood="Centro",
        city="Sao Paulo",
        state="SP",
        is_default=True,
    )
    db.add(address)
    db.commit()
    return user.id, address.id


def _seed_variant(db: Session, *, stock_qty: int | None, price_cents: int = 5990) -> tuple[uuid.UUID, uuid.UUID]:
    product = Product(
        slug=f"almofada-conc-{uuid.uuid4().hex[:8]}",
        name="Almofada Concorrencia",
        product_type=ProductType.ALMOFADA,
        print_mode=PrintMode.READY_MADE,
        description="Almofada para teste de concorrencia.",
        production_days=1,
        active=True,
    )
    db.add(product)
    db.flush()

    variant = ProductVariant(
        product_id=product.id,
        sku=f"SKU-CONC-{uuid.uuid4().hex[:8]}",
        attributes={"size": "45x45"},
        price_cents=price_cents,
        stock_qty=stock_qty,
        weight_grams=350,
        height_cm=10,
        width_cm=45,
        length_cm=45,
    )
    db.add(variant)
    db.commit()
    return product.id, variant.id


def test_concurrent_mock_checkouts_do_not_oversell(db: Session, tmp_path: Path) -> None:
    user_a, addr_a = _seed_customer_and_address(db, "a")
    user_b, addr_b = _seed_customer_and_address(db, "b")
    product_id, variant_id = _seed_variant(db, stock_qty=1)

    storage = LocalStorageAdapter(tmp_path / "storage")
    barrier = threading.Barrier(2, timeout=10)

    def worker(user_id: uuid.UUID, address_id: uuid.UUID) -> tuple[str, object]:
        session = SessionLocal()
        try:
            user = session.get(User, user_id)
            assert user is not None
            payload = OrderCreate(
                address_id=address_id,
                shipping_service_code="mock_pac",
                items=[
                    OrderItemCreate(
                        product_id=product_id,
                        variant_id=variant_id,
                        quantity=1,
                    )
                ],
            )
            barrier.wait()
            order = order_service.create_order(
                session, user=user, payload=payload, storage=storage
            )
            barrier.wait()
            payment_service.create_order_checkout(
                session,
                user=user,
                order_id=order.id,
                payment_provider=MockPaymentProvider("test-secret"),
            )
            return ("ok", order.id)
        except HTTPException as exc:
            return ("http_error", exc)
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker, user_a, addr_a)
        f2 = pool.submit(worker, user_b, addr_b)
        results = [f1.result(), f2.result()]

    successes = [r for r in results if r[0] == "ok"]
    assert len(successes) == 1
    error, = [result for key, result in results if key == "http_error"]
    assert isinstance(error, HTTPException)
    assert error.status_code == 409
    assert error.detail["code"] == "insufficient_stock"

    db.expire_all()
    variant = db.get(ProductVariant, variant_id)
    assert variant is not None
    assert variant.stock_qty == 0
    orders = db.scalars(select(Order)).all()
    assert len(orders) == 2
    assert sum(order.stock_reserved for order in orders) == 1
    assert sum(order.external_payment_id is not None for order in orders) == 1


def test_concurrent_multi_variant_orders_no_deadlock(db: Session, tmp_path: Path) -> None:
    user_a, addr_a = _seed_customer_and_address(db, "dl-a")
    user_b, addr_b = _seed_customer_and_address(db, "dl-b")
    prod_a, var_a = _seed_variant(db, stock_qty=10, price_cents=5000)
    prod_b, var_b = _seed_variant(db, stock_qty=10, price_cents=7000)

    storage = LocalStorageAdapter(tmp_path / "storage")
    barrier = threading.Barrier(2, timeout=10)

    def worker(
        user_id: uuid.UUID,
        address_id: uuid.UUID,
        ordered_pairs: list[tuple[uuid.UUID, uuid.UUID]],
    ) -> uuid.UUID:
        session = SessionLocal()
        try:
            user = session.get(User, user_id)
            assert user is not None
            payload = OrderCreate(
                address_id=address_id,
                shipping_service_code="mock_pac",
                items=[
                    OrderItemCreate(product_id=pid, variant_id=vid, quantity=1)
                    for pid, vid in ordered_pairs
                ],
            )
            barrier.wait()
            order = order_service.create_order(
                session, user=user, payload=payload, storage=storage
            )
            return order.id
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        # Ordem oposta no payload (A->B vs B->A); lock ordenado por variant.id evita deadlock.
        f1 = pool.submit(worker, user_a, addr_a, [(prod_a, var_a), (prod_b, var_b)])
        f2 = pool.submit(worker, user_b, addr_b, [(prod_b, var_b), (prod_a, var_a)])
        order_ids = [f1.result(), f2.result()]

    assert len(set(order_ids)) == 2
    db.expire_all()
    assert db.get(ProductVariant, var_a).stock_qty == 10  # type: ignore[union-attr]
    assert db.get(ProductVariant, var_b).stock_qty == 10  # type: ignore[union-attr]


def test_stock_check_constraint_blocks_negative(db: Session) -> None:
    _, variant_id = _seed_variant(db, stock_qty=1)

    with pytest.raises(IntegrityError):
        db.execute(
            update(ProductVariant)
            .where(ProductVariant.id == variant_id)
            .values(stock_qty=-1)
        )
        db.commit()
    db.rollback()

    db.expire_all()
    variant = db.get(ProductVariant, variant_id)
    assert variant is not None
    assert variant.stock_qty == 1
