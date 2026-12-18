"""Testes HTTP da Etapa 9: Módulo Financeiro do Painel Admin."""

from collections.abc import Generator
import csv
from datetime import date, datetime, timezone
import io
import itertools
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.main import app
from app.models.order import FulfillmentStatus, Order, OrderItem, PaymentStatus
from app.models.product import PrintMode, Product, ProductType, ProductVariant
from app.models.user import User, UserRole
from app.services import admin_finance_service
from app.services.admin_finance_service import (
    FinancePeriod,
    resolve_period,
    sanitize_csv_cell,
)
from scripts.create_admin import create_admin_user

_seq = itertools.count(1)


# --------------------------------------------------------------------------- #
# Fixtures & Helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def admin_client(db: Session) -> Generator[TestClient, None, None]:
    create_admin_user(
        db,
        name="Admin Financeiro",
        email="admin.finance@example.com",
        password="AdminPassword123!",
        cpf_cnpj="11222333000181",
        phone="11988887777",
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "admin.finance@example.com", "password": "AdminPassword123!"},
        )
        assert resp.status_code == 200, resp.text
        yield client


@pytest.fixture
def customer_client(db: Session) -> Generator[TestClient, None, None]:
    with TestClient(app) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "name": "Cliente Comum",
                "email": "cliente.comum@example.com",
                "password": "CustomerPassword123!",
                "cpf_cnpj": "12345678901",
                "phone": "11999990000",
            },
        )
        assert reg.status_code == 201, reg.text
        login = client.post(
            "/api/v1/auth/login",
            json={
                "email": "cliente.comum@example.com",
                "password": "CustomerPassword123!",
            },
        )
        assert login.status_code == 200, login.text
        yield client


def make_user(db: Session, *, name: str, email: str) -> User:
    user = User(
        name=name,
        email=email,
        password_hash=hash_password("TestPassword123!"),
        cpf_cnpj=f"{uuid.uuid4().int % 10**11:011d}",
        phone="11999990000",
        role=UserRole.CUSTOMER,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def make_product_and_variant(
    db: Session, *, name: str, price_cents: int
) -> tuple[Product, ProductVariant]:
    n = next(_seq)
    product = Product(
        slug=f"almofada-{n}-{uuid.uuid4().hex[:6]}",
        name=name,
        product_type=ProductType.ALMOFADA,
        print_mode=PrintMode.READY_MADE,
        description="Almofada teste financeiro",
        production_days=2,
        active=True,
    )
    db.add(product)
    db.flush()
    variant = ProductVariant(
        product_id=product.id,
        sku=f"FIN-SKU-{n}-{uuid.uuid4().hex[:6]}",
        attributes={"tamanho": "45x45"},
        price_cents=price_cents,
        stock_qty=50,
        weight_grams=400,
        height_cm=15,
        width_cm=45,
        length_cm=45,
        active=True,
    )
    db.add(variant)
    db.commit()
    db.refresh(product)
    db.refresh(variant)
    return product, variant


def make_order(
    db: Session,
    *,
    user: User,
    items_spec: list[tuple[Product, ProductVariant, int, int]],
    shipping_cents: int,
    payment_status: PaymentStatus,
    created_at: datetime,
    paid_at: datetime | None = None,
) -> Order:
    subtotal_cents = sum(qty * unit_price for _, _, qty, unit_price in items_spec)
    order = Order(
        user_id=user.id,
        shipping_address_snapshot={
            "recipient": user.name,
            "street": "Rua Teste",
            "number": "100",
            "neighborhood": "Centro",
            "city": "Sao Paulo",
            "state": "SP",
            "cep": "01001000",
        },
        subtotal_cents=subtotal_cents,
        shipping_cents=shipping_cents,
        total_cents=subtotal_cents + shipping_cents,
        payment_status=payment_status,
        fulfillment_status=(
            FulfillmentStatus.PAID_IN_PRODUCTION
            if payment_status == PaymentStatus.PAID
            else FulfillmentStatus.PENDING_PAYMENT
        ),
        created_at=created_at,
        paid_at=paid_at,
    )
    db.add(order)
    db.flush()

    for idx, (product, variant, qty, unit_price) in enumerate(items_spec):
        db.add(
            OrderItem(
                order_id=order.id,
                variant_id=variant.id,
                product_id=product.id,
                position=idx,
                quantity=qty,
                unit_price_cents=unit_price,
                product_name_snapshot=product.name,
                sku_snapshot=variant.sku,
                variant_attributes_snapshot=variant.attributes,
                print_mode_snapshot=product.print_mode,
            )
        )
    db.commit()
    db.refresh(order)
    return order


# --------------------------------------------------------------------------- #
# 1. Autenticação / Autorização (401 / 403)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/admin/finance/summary",
        "/api/v1/admin/finance/transactions",
        "/api/v1/admin/finance/export.csv",
    ],
)
def test_finance_routes_reject_unauthenticated_and_non_admin(
    client: TestClient,
    customer_client: TestClient,
    path: str,
) -> None:
    unauth = client.get(path)
    assert unauth.status_code == 401

    forbidden = customer_client.get(path)
    assert forbidden.status_code == 403


# --------------------------------------------------------------------------- #
# 2. Validação de Períodos e Presets
# --------------------------------------------------------------------------- #


def test_period_validation_rejects_invalid_ranges(admin_client: TestClient) -> None:
    # custom sem datas
    resp = admin_client.get("/api/v1/admin/finance/summary", params={"period": "custom"})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "custom_period_requires_dates"

    # start_date > end_date
    resp = admin_client.get(
        "/api/v1/admin/finance/summary",
        params={
            "period": "custom",
            "start_date": "2026-06-20",
            "end_date": "2026-06-10",
        },
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_date_range"

    # intervalo > 366 dias
    resp = admin_client.get(
        "/api/v1/admin/finance/summary",
        params={
            "period": "custom",
            "start_date": "2025-01-01",
            "end_date": "2026-01-02",
        },
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "period_range_too_large"


def test_resolve_period_presets() -> None:
    today = date(2026, 3, 15)

    p_today = resolve_period(FinancePeriod.TODAY, today_override=today)
    assert (p_today.start_date, p_today.end_date) == (date(2026, 3, 15), date(2026, 3, 15))

    p_7d = resolve_period(FinancePeriod.LAST_7_DAYS, today_override=today)
    assert (p_7d.start_date, p_7d.end_date) == (date(2026, 3, 9), date(2026, 3, 15))

    p_30d = resolve_period(FinancePeriod.LAST_30_DAYS, today_override=today)
    assert (p_30d.start_date, p_30d.end_date) == (date(2026, 2, 14), date(2026, 3, 15))

    p_curr = resolve_period(FinancePeriod.CURRENT_MONTH, today_override=today)
    assert (p_curr.start_date, p_curr.end_date) == (date(2026, 3, 1), date(2026, 3, 15))

    p_prev = resolve_period(FinancePeriod.PREVIOUS_MONTH, today_override=date(2026, 1, 10))
    assert (p_prev.start_date, p_prev.end_date) == (date(2025, 12, 1), date(2025, 12, 31))


# --------------------------------------------------------------------------- #
# 3. KPIs com divisão por zero e cálculo exato em centavos
# --------------------------------------------------------------------------- #


def test_summary_empty_period_handles_zero_division(admin_client: TestClient) -> None:
    resp = admin_client.get(
        "/api/v1/admin/finance/summary",
        params={
            "period": "custom",
            "start_date": "2026-05-01",
            "end_date": "2026-05-03",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["date_reference"] == "paid_at_or_created_at"
    assert data["timezone"] == "America/Sao_Paulo"
    assert data["granularity"] == "day"

    kpis = data["kpis"]
    assert kpis == {
        "gross_revenue_cents": 0,
        "products_revenue_cents": 0,
        "shipping_revenue_cents": 0,
        "discount_cents": 0,
        "refunded_cents": 0,
        "refunded_count": 0,
        "refund_rate_orders_pct": 0.0,
        "refund_rate_revenue_pct": 0.0,
        "net_revenue_cents": 0,
        "average_ticket_cents": 0,
        "paid_count": 0,
        "pending_count": 0,
        "pending_cents": 0,
        "failed_count": 0,
        "failed_cents": 0,
    }
    assert len(data["timeseries"]) == 3
    assert [p["date"] for p in data["timeseries"]] == [
        "2026-05-01",
        "2026-05-02",
        "2026-05-03",
    ]
    assert all(p["paid_cents"] == 0 and p["refunded_cents"] == 0 for p in data["timeseries"])
    assert data["status_breakdown"] == [
        {"status": "PAID", "count": 0, "total_cents": 0},
        {"status": "PENDING", "count": 0, "total_cents": 0},
        {"status": "FAILED", "count": 0, "total_cents": 0},
        {"status": "REFUNDED", "count": 0, "total_cents": 0},
    ]
    assert data["top_sold_products"] == []
    assert data["top_refunded_products"] == []


def test_summary_exact_kpis_breakdown_and_timeseries(
    db: Session, admin_client: TestClient
) -> None:
    u1 = make_user(db, name="Ana Silva", email="ana@example.com")
    p1, v1 = make_product_and_variant(db, name="Almofada Floral", price_cents=5000)
    p2, v2 = make_product_and_variant(db, name="Xuxao Linho", price_cents=12000)

    # PAID #1: produtos 10000 + frete 1500 = 11500 (dia 10/06)
    make_order(
        db,
        user=u1,
        items_spec=[(p1, v1, 2, 5000)],
        shipping_cents=1500,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 6, 10, 14, 0, tzinfo=timezone.utc),
        paid_at=datetime(2026, 6, 10, 15, 0, tzinfo=timezone.utc),
    )
    # PAID #2: produtos 12000 + frete 2001 = 14001 (dia 12/06)
    make_order(
        db,
        user=u1,
        items_spec=[(p2, v2, 1, 12000)],
        shipping_cents=2001,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 6, 12, 14, 0, tzinfo=timezone.utc),
        paid_at=datetime(2026, 6, 12, 15, 0, tzinfo=timezone.utc),
    )
    # REFUNDED #1: produtos 5000 + frete 1000 = 6000 (dia 12/06)
    make_order(
        db,
        user=u1,
        items_spec=[(p1, v1, 1, 5000)],
        shipping_cents=1000,
        payment_status=PaymentStatus.REFUNDED,
        created_at=datetime(2026, 6, 12, 16, 0, tzinfo=timezone.utc),
        paid_at=datetime(2026, 6, 12, 16, 30, tzinfo=timezone.utc),
    )
    # PENDING #1: 5000 + 1200 = 6200 (sem paid_at -> cai pelo created_at)
    make_order(
        db,
        user=u1,
        items_spec=[(p1, v1, 1, 5000)],
        shipping_cents=1200,
        payment_status=PaymentStatus.PENDING,
        created_at=datetime(2026, 6, 11, 15, 0, tzinfo=timezone.utc),
        paid_at=None,
    )
    # FAILED #1: 12000 + 1800 = 13800
    make_order(
        db,
        user=u1,
        items_spec=[(p2, v2, 1, 12000)],
        shipping_cents=1800,
        payment_status=PaymentStatus.FAILED,
        created_at=datetime(2026, 6, 11, 18, 0, tzinfo=timezone.utc),
        paid_at=None,
    )
    # Pedido fora do período (dia 09/06) — não deve entrar
    make_order(
        db,
        user=u1,
        items_spec=[(p1, v1, 5, 5000)],
        shipping_cents=1000,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 6, 9, 15, 0, tzinfo=timezone.utc),
        paid_at=datetime(2026, 6, 9, 15, 0, tzinfo=timezone.utc),
    )

    resp = admin_client.get(
        "/api/v1/admin/finance/summary",
        params={
            "period": "custom",
            "start_date": "2026-06-10",
            "end_date": "2026-06-13",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    kpis = data["kpis"]

    # gross = 11500 + 14001 + 6000 = 31501
    # products = 10000 + 12000 + 5000 = 27000
    # shipping = 1500 + 2001 + 1000 = 4501
    # net = 31501 - 6000 = 25501
    # avg_ticket = round(25501 / 2) = 12751 (ROUND_HALF_UP)
    # refund_rate_orders_pct = 1 / 3 * 100 = 33.33
    # refund_rate_revenue_pct = 6000 / 31501 * 100 = 19.05
    assert kpis["gross_revenue_cents"] == 31501
    assert kpis["products_revenue_cents"] == 27000
    assert kpis["shipping_revenue_cents"] == 4501
    assert kpis["discount_cents"] == 0
    assert kpis["refunded_cents"] == 6000
    assert kpis["refunded_count"] == 1
    assert kpis["refund_rate_orders_pct"] == 33.33
    assert kpis["refund_rate_revenue_pct"] == 19.05
    assert kpis["net_revenue_cents"] == 25501
    assert kpis["average_ticket_cents"] == 12751
    assert kpis["paid_count"] == 2
    assert kpis["pending_count"] == 1
    assert kpis["pending_cents"] == 6200
    assert kpis["failed_count"] == 1
    assert kpis["failed_cents"] == 13800

    # Série temporal com preenchimento de dias zerados (10, 11, 12, 13)
    ts = data["timeseries"]
    assert len(ts) == 4
    assert ts[0] == {
        "label": "10/06",
        "date": "2026-06-10",
        "paid_cents": 11500,
        "refunded_cents": 0,
        "paid_count": 1,
        "refunded_count": 0,
    }
    assert ts[1] == {
        "label": "11/06",
        "date": "2026-06-11",
        "paid_cents": 0,
        "refunded_cents": 0,
        "paid_count": 0,
        "refunded_count": 0,
    }
    assert ts[2] == {
        "label": "12/06",
        "date": "2026-06-12",
        "paid_cents": 14001,
        "refunded_cents": 6000,
        "paid_count": 1,
        "refunded_count": 1,
    }
    assert ts[3] == {
        "label": "13/06",
        "date": "2026-06-13",
        "paid_cents": 0,
        "refunded_cents": 0,
        "paid_count": 0,
        "refunded_count": 0,
    }

    assert data["status_breakdown"] == [
        {"status": "PAID", "count": 2, "total_cents": 25501},
        {"status": "PENDING", "count": 1, "total_cents": 6200},
        {"status": "FAILED", "count": 1, "total_cents": 13800},
        {"status": "REFUNDED", "count": 1, "total_cents": 6000},
    ]


# --------------------------------------------------------------------------- #
# 4. Conversão de Fuso Horário (America/Sao_Paulo) na virada do dia
# --------------------------------------------------------------------------- #


def test_timezone_sao_paulo_day_boundary(db: Session, admin_client: TestClient) -> None:
    u1 = make_user(db, name="Bruno Costa", email="bruno@example.com")
    p1, v1 = make_product_and_variant(db, name="Almofada Noite", price_cents=8000)

    # 23:30 BRT de 2026-06-10 == 2026-06-11 02:30:00 UTC -> deve cair em 2026-06-10!
    make_order(
        db,
        user=u1,
        items_spec=[(p1, v1, 1, 8000)],
        shipping_cents=1000,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 6, 11, 2, 0, tzinfo=timezone.utc),
        paid_at=datetime(2026, 6, 11, 2, 30, tzinfo=timezone.utc),
    )
    # 00:15 BRT de 2026-06-11 == 2026-06-11 03:15:00 UTC -> deve cair em 2026-06-11!
    make_order(
        db,
        user=u1,
        items_spec=[(p1, v1, 2, 8000)],
        shipping_cents=1000,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 6, 11, 3, 10, tzinfo=timezone.utc),
        paid_at=datetime(2026, 6, 11, 3, 15, tzinfo=timezone.utc),
    )

    # Consulta apenas 2026-06-10 -> só a venda de 23:30 BRT (9000)
    resp_day10 = admin_client.get(
        "/api/v1/admin/finance/summary",
        params={
            "period": "custom",
            "start_date": "2026-06-10",
            "end_date": "2026-06-10",
        },
    )
    assert resp_day10.status_code == 200
    d10 = resp_day10.json()
    assert d10["kpis"]["paid_count"] == 1
    assert d10["kpis"]["net_revenue_cents"] == 9000
    assert d10["timeseries"] == [
        {
            "label": "10/06",
            "date": "2026-06-10",
            "paid_cents": 9000,
            "refunded_cents": 0,
            "paid_count": 1,
            "refunded_count": 0,
        }
    ]

    # Consulta 2026-06-10 a 2026-06-11 -> separa corretamente os dois dias
    resp_both = admin_client.get(
        "/api/v1/admin/finance/summary",
        params={
            "period": "custom",
            "start_date": "2026-06-10",
            "end_date": "2026-06-11",
        },
    )
    assert resp_both.status_code == 200
    ts = resp_both.json()["timeseries"]
    assert ts[0]["date"] == "2026-06-10"
    assert ts[0]["paid_cents"] == 9000
    assert ts[1]["date"] == "2026-06-11"
    assert ts[1]["paid_cents"] == 17000


def test_summary_monthly_granularity_fills_zero_months(
    db: Session, admin_client: TestClient
) -> None:
    u1 = make_user(db, name="Carla Dias", email="carla@example.com")
    p1, v1 = make_product_and_variant(db, name="Xuxao Anual", price_cents=10000)

    make_order(
        db,
        user=u1,
        items_spec=[(p1, v1, 1, 10000)],
        shipping_cents=500,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 1, 15, 15, 0, tzinfo=timezone.utc),
        paid_at=datetime(2026, 1, 15, 15, 0, tzinfo=timezone.utc),
    )
    make_order(
        db,
        user=u1,
        items_spec=[(p1, v1, 1, 10000)],
        shipping_cents=500,
        payment_status=PaymentStatus.REFUNDED,
        created_at=datetime(2026, 4, 10, 15, 0, tzinfo=timezone.utc),
        paid_at=datetime(2026, 4, 10, 15, 0, tzinfo=timezone.utc),
    )

    resp = admin_client.get(
        "/api/v1/admin/finance/summary",
        params={
            "period": "custom",
            "start_date": "2026-01-01",
            "end_date": "2026-04-30",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["granularity"] == "month"
    assert [p["date"] for p in data["timeseries"]] == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
    ]
    assert data["timeseries"][0]["paid_cents"] == 10500
    assert data["timeseries"][1]["paid_cents"] == 0
    assert data["timeseries"][2]["paid_cents"] == 0
    assert data["timeseries"][3]["refunded_cents"] == 10500


# --------------------------------------------------------------------------- #
# 5. Rankings Top 5 (mais vendidos e mais estornados)
# --------------------------------------------------------------------------- #


def test_summary_top_sold_and_top_refunded_rankings(
    db: Session, admin_client: TestClient
) -> None:
    u1 = make_user(db, name="Diego Lima", email="diego@example.com")
    products = [
        make_product_and_variant(db, name=f"Produto {i}", price_cents=1000 * i)
        for i in range(1, 7)
    ]

    # 6 produtos em pedidos PAID com quantidades distintas (6..1)
    for idx, (prod, var) in enumerate(products, start=1):
        make_order(
            db,
            user=u1,
            items_spec=[(prod, var, idx, var.price_cents)],
            shipping_cents=500,
            payment_status=PaymentStatus.PAID,
            created_at=datetime(2026, 7, 10, 15, 0, tzinfo=timezone.utc),
            paid_at=datetime(2026, 7, 10, 15, 0, tzinfo=timezone.utc),
        )

    # 6 produtos em pedidos REFUNDED com quantidades inversas (7 - idx)
    for idx, (prod, var) in enumerate(products, start=1):
        make_order(
            db,
            user=u1,
            items_spec=[(prod, var, 7 - idx, var.price_cents)],
            shipping_cents=500,
            payment_status=PaymentStatus.REFUNDED,
            created_at=datetime(2026, 7, 11, 15, 0, tzinfo=timezone.utc),
            paid_at=datetime(2026, 7, 11, 15, 0, tzinfo=timezone.utc),
        )

    resp = admin_client.get(
        "/api/v1/admin/finance/summary",
        params={
            "period": "custom",
            "start_date": "2026-07-01",
            "end_date": "2026-07-31",
        },
    )
    assert resp.status_code == 200
    data = resp.json()

    top_sold = data["top_sold_products"]
    assert len(top_sold) == 5
    assert [item["product_name"] for item in top_sold] == [
        "Produto 6",
        "Produto 5",
        "Produto 4",
        "Produto 3",
        "Produto 2",
    ]
    assert top_sold[0]["units"] == 6
    assert top_sold[0]["revenue_cents"] == 36000

    top_refunded = data["top_refunded_products"]
    assert len(top_refunded) == 5
    assert [item["product_name"] for item in top_refunded] == [
        "Produto 1",
        "Produto 2",
        "Produto 3",
        "Produto 4",
        "Produto 5",
    ]
    assert top_refunded[0]["units"] == 6
    assert top_refunded[0]["refunded_cents"] == 6000


# --------------------------------------------------------------------------- #
# 6. Movimentações Paginadas, Filtros e Busca
# --------------------------------------------------------------------------- #


def test_transactions_pagination_filters_and_search(
    db: Session, admin_client: TestClient
) -> None:
    u_alice = make_user(db, name="Alice Ferreira", email="alice@loja.com")
    u_bob = make_user(db, name="Bob Martins", email="bob@outro.com")
    p1, v1 = make_product_and_variant(db, name="Almofada Veludo", price_cents=7500)

    o1 = make_order(
        db,
        user=u_alice,
        items_spec=[(p1, v1, 1, 7500)],
        shipping_cents=1000,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 8, 1, 15, 0, tzinfo=timezone.utc),
        paid_at=datetime(2026, 8, 1, 15, 30, tzinfo=timezone.utc),
    )
    o2 = make_order(
        db,
        user=u_bob,
        items_spec=[(p1, v1, 2, 7500)],
        shipping_cents=1500,
        payment_status=PaymentStatus.REFUNDED,
        created_at=datetime(2026, 8, 2, 15, 0, tzinfo=timezone.utc),
        paid_at=datetime(2026, 8, 2, 15, 30, tzinfo=timezone.utc),
    )
    o3 = make_order(
        db,
        user=u_alice,
        items_spec=[(p1, v1, 3, 7500)],
        shipping_cents=2000,
        payment_status=PaymentStatus.PENDING,
        created_at=datetime(2026, 8, 3, 15, 0, tzinfo=timezone.utc),
        paid_at=None,
    )

    # Paginação ordenada do mais recente para o mais antigo (o3 -> o2 -> o1)
    page1 = admin_client.get(
        "/api/v1/admin/finance/transactions",
        params={
            "period": "custom",
            "start_date": "2026-08-01",
            "end_date": "2026-08-10",
            "page": 1,
            "page_size": 2,
        },
    )
    assert page1.status_code == 200
    body1 = page1.json()
    assert body1["date_reference"] == "paid_at_or_created_at"
    assert body1["total"] == 3
    assert body1["page"] == 1
    assert body1["page_size"] == 2
    assert body1["total_pages"] == 2
    assert [i["order_id"] for i in body1["items"]] == [str(o3.id), str(o2.id)]
    assert body1["items"][0]["items_count"] == 3
    assert body1["items"][0]["products_cents"] == 22500
    assert body1["items"][0]["shipping_cents"] == 2000
    assert body1["items"][0]["total_cents"] == 24500
    assert body1["items"][0]["payment_status"] == "PENDING"

    page2 = admin_client.get(
        "/api/v1/admin/finance/transactions",
        params={
            "period": "custom",
            "start_date": "2026-08-01",
            "end_date": "2026-08-10",
            "page": 2,
            "page_size": 2,
        },
    )
    assert page2.status_code == 200
    assert [i["order_id"] for i in page2.json()["items"]] == [str(o1.id)]

    # Filtro por status
    only_refunded = admin_client.get(
        "/api/v1/admin/finance/transactions",
        params={
            "period": "custom",
            "start_date": "2026-08-01",
            "end_date": "2026-08-10",
            "status": "REFUNDED",
        },
    )
    assert only_refunded.status_code == 200
    assert [i["order_id"] for i in only_refunded.json()["items"]] == [str(o2.id)]

    # Busca por nome
    by_name = admin_client.get(
        "/api/v1/admin/finance/transactions",
        params={
            "period": "custom",
            "start_date": "2026-08-01",
            "end_date": "2026-08-10",
            "search": "Bob",
        },
    )
    assert [i["order_id"] for i in by_name.json()["items"]] == [str(o2.id)]

    # Busca por e-mail
    by_email = admin_client.get(
        "/api/v1/admin/finance/transactions",
        params={
            "period": "custom",
            "start_date": "2026-08-01",
            "end_date": "2026-08-10",
            "search": "alice@loja.com",
        },
    )
    assert [i["order_id"] for i in by_email.json()["items"]] == [str(o3.id), str(o1.id)]

    # Busca por ID do pedido
    by_id = admin_client.get(
        "/api/v1/admin/finance/transactions",
        params={
            "period": "custom",
            "start_date": "2026-08-01",
            "end_date": "2026-08-10",
            "search": str(o1.id),
        },
    )
    assert [i["order_id"] for i in by_id.json()["items"]] == [str(o1.id)]


# --------------------------------------------------------------------------- #
# 7. Exportação CSV (BOM, separador ;, formato BRL/BRT, anti-formula injection)
# --------------------------------------------------------------------------- #


def test_csv_formula_injection_sanitizer() -> None:
    assert sanitize_csv_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert sanitize_csv_cell("+cmd|' /C calc'!A0") == "'+cmd|' /C calc'!A0"
    assert sanitize_csv_cell("-1+1") == "'-1+1"
    assert sanitize_csv_cell("@SUM(1+1)") == "'@SUM(1+1)"
    assert sanitize_csv_cell("\t=1+1") == "'\t=1+1"
    assert sanitize_csv_cell("\r=1+1") == "'\r=1+1"
    assert sanitize_csv_cell("  =SUM(A1)") == "'  =SUM(A1)"
    assert sanitize_csv_cell("Maria Clara") == "Maria Clara"


@pytest.mark.parametrize("name", ["=SUM(A1:A10)", "\n=1+1", "\u2003=cmd", "＝1+1", "\u200b\x01＋ação"])
def test_export_csv_format_timezone_and_formula_neutralization(
    db: Session, admin_client: TestClient, name: str
) -> None:
    u_malicious = make_user(
        db,
        name=name,
        email="+evil@example.com",
    )
    p1, v1 = make_product_and_variant(db, name="Almofada CSV", price_cents=12000)

    # 23:45 BRT de 2026-09-10 == 2026-09-11 02:45:00 UTC
    order = make_order(
        db,
        user=u_malicious,
        items_spec=[(p1, v1, 1, 12000)],
        shipping_cents=1550,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 9, 11, 2, 40, tzinfo=timezone.utc),
        paid_at=datetime(2026, 9, 11, 2, 45, tzinfo=timezone.utc),
    )

    resp = admin_client.get(
        "/api/v1/admin/finance/export.csv",
        params={
            "period": "custom",
            "start_date": "2026-09-10",
            "end_date": "2026-09-10",
            "status": "PAID",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/csv")
    assert (
        resp.headers["content-disposition"]
        == 'attachment; filename="financeiro-2026-09-10-a-2026-09-10.csv"'
    )

    raw = resp.content
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
    text = raw.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    assert len(rows) == 2
    assert rows[0] == [
        "Pedido",
        "Data",
        "Cliente",
        "E-mail",
        "Itens",
        "Produtos (R$)",
        "Frete (R$)",
        "Total (R$)",
        "Status",
    ]
    assert rows[1] == [
        str(order.id),
        "10/09/2026 23:45:00",
        "'" + name,
        "'+evil@example.com",
        "1",
        "120,00",
        "15,50",
        "135,50",
        "PAID",
    ]


def test_finance_extreme_inputs(admin_client: TestClient) -> None:
    for endpoint in ("summary", "transactions", "export.csv"):
        path = f"/api/v1/admin/finance/{endpoint}"
        params = {"period": "custom", "start_date": "9999-12-30", "end_date": "9999-12-31"}
        assert admin_client.get(path, params=params).status_code == 422
        if endpoint != "summary":
            assert admin_client.get(path, params={"search": "a\x00b"}).status_code == 422


def test_summary_multiple_lines_and_variants(db: Session, admin_client: TestClient) -> None:
    user = make_user(db, name="Ana", email="ana@example.com")
    p1, v1 = make_product_and_variant(db, name="Floral", price_cents=1000)
    p2, v2 = make_product_and_variant(db, name="Linho", price_cents=3000)
    other = ProductVariant(
        product_id=p1.id, sku="FLORAL-50", attributes={"tamanho": "50x50"},
        price_cents=1500, stock_qty=10, weight_grams=400, height_cm=15,
        width_cm=50, length_cm=50, active=True,
    )
    db.add(other)
    db.flush()
    now = datetime.now(timezone.utc)
    make_order(
        db, user=user, items_spec=[(p1, v1, 2, 1000), (p1, other, 3, 1500), (p2, v2, 1, 3000)],
        shipping_cents=751, payment_status=PaymentStatus.PAID, created_at=now, paid_at=now,
    )
    data = admin_client.get("/api/v1/admin/finance/summary").json()
    assert data["kpis"]["paid_count"] == 1
    assert data["kpis"]["gross_revenue_cents"] == 10251
    assert data["kpis"]["shipping_revenue_cents"] == 751
    assert data["top_sold_products"] == [
        {"product_id": str(p1.id), "product_name": "Floral", "units": 5, "revenue_cents": 6500},
        {"product_id": str(p2.id), "product_name": "Linho", "units": 1, "revenue_cents": 3000},
    ]


def test_year_boundary_and_csv_limit(
    db: Session, admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = make_user(db, name="Bia", email="bia@example.com")
    product, variant = make_product_and_variant(db, name="Linho", price_cents=1000)
    for qty, paid_at in enumerate((
        datetime(2027, 1, 1, 2, 59, 59, 999999, tzinfo=timezone.utc),
        datetime(2027, 1, 1, 3, tzinfo=timezone.utc),
    ), start=1):
        make_order(
            db, user=user, items_spec=[(product, variant, qty, 1000)], shipping_cents=100,
            payment_status=PaymentStatus.PAID,
            created_at=datetime(2026, 12, 30, 12, tzinfo=timezone.utc), paid_at=paid_at,
        )

    params = {"period": "custom", "start_date": "2026-12-31", "end_date": "2027-01-01"}
    data = admin_client.get("/api/v1/admin/finance/summary", params=params).json()
    assert [(p["date"], p["paid_cents"]) for p in data["timeseries"]] == [
        ("2026-12-31", 1100), ("2027-01-01", 2100),
    ]
    monkeypatch.setattr(admin_finance_service, "MAX_EXPORT_ROWS", 1)
    path = "/api/v1/admin/finance/export.csv"
    response = admin_client.get(path, params=params)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "export_limit_exceeded"
    response = admin_client.get(path, params={**params, "end_date": "2026-12-31"})
    assert response.status_code == 200
    assert "31/12/2026 23:59:59" in response.text
    assert "01/01/2027" not in response.text
