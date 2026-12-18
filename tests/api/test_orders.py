"""Testes HTTP da Etapa 3A: pedidos / checkout backend."""

from collections.abc import Callable, Generator
import io
import itertools
from pathlib import Path
from typing import Any
import uuid

from datetime import UTC, datetime
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.main import app
from app.models.address import Address
from app.models.order import FulfillmentStatus, Order, PaymentStatus
from app.models.product import PrintMode, Product, ProductType, ProductVariant
from app.models.user import User
from app.services.storage.local import LocalStorageAdapter
from app.services.storage_service import get_storage_adapter_dep
from scripts.create_admin import create_admin_user

PASSWORD = "CustomerPassword123!"
_seq = itertools.count(1)


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def storage(tmp_path: Path) -> Generator[LocalStorageAdapter, None, None]:
    adapter = LocalStorageAdapter(tmp_path / "storage_root")
    app.dependency_overrides[get_storage_adapter_dep] = lambda: adapter
    try:
        yield adapter
    finally:
        app.dependency_overrides.pop(get_storage_adapter_dep, None)


class Customer:
    def __init__(self, client: TestClient, user_id: uuid.UUID, email: str) -> None:
        self.client = client
        self.id = user_id
        self.email = email


@pytest.fixture
def make_customer(db: Session) -> Generator[Callable[[], Customer], None, None]:
    clients: list[TestClient] = []

    def _make() -> Customer:
        n = next(_seq)
        client = TestClient(app)
        clients.append(client)
        email = f"cliente{n}.{uuid.uuid4().hex[:8]}@example.com"
        cpf = f"{uuid.uuid4().int % 10**11:011d}"
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "name": f"Cliente {n}",
                "email": email,
                "password": PASSWORD,
                "cpf_cnpj": cpf,
                "phone": "11999990000",
            },
        )
        assert reg.status_code == 201, reg.text
        user_id = uuid.UUID(reg.json()["id"])
        user = db.get(User, user_id)
        assert user is not None
        user.email_verified_at = datetime.now(UTC)
        db.commit()
        login = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert login.status_code == 200, login.text
        return Customer(client, user_id, email)

    yield _make
    for c in clients:
        c.close()


@pytest.fixture
def customer(make_customer: Callable[[], Customer]) -> Customer:
    return make_customer()


@pytest.fixture
def admin_client(db: Session) -> Generator[TestClient, None, None]:
    create_admin_user(
        db,
        name="Admin Pedidos",
        email="admin.orders@example.com",
        password="AdminPassword123!",
        cpf_cnpj="11222333000181",
        phone="11988887777",
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "admin.orders@example.com", "password": "AdminPassword123!"},
        )
        assert resp.status_code == 200
        yield client


def make_address(db: Session, user_id: uuid.UUID) -> Address:
    address = Address(
        user_id=user_id,
        zip_code="01001-000",
        street="Praca da Se",
        number="100",
        complement="Apto 1",
        neighborhood="Se",
        city="Sao Paulo",
        state="SP",
        is_default=True,
    )
    db.add(address)
    db.commit()
    db.refresh(address)
    return address


def make_variant(
    db: Session,
    *,
    print_mode: PrintMode = PrintMode.READY_MADE,
    price_cents: int = 5990,
    stock_qty: int | None = 10,
    active: bool = True,
    product: Product | None = None,
) -> ProductVariant:
    if product is None:
        n = next(_seq)
        product = Product(
            slug=f"almofada-{n}-{uuid.uuid4().hex[:6]}",
            name=f"Almofada Teste {n}",
            product_type=ProductType.ALMOFADA,
            print_mode=print_mode,
            description="Almofada de teste.",
            production_days=2,
            active=active,
        )
        db.add(product)
        db.flush()
    variant = ProductVariant(
        product_id=product.id,
        sku=f"SKU-{uuid.uuid4().hex[:10]}",
        attributes={"size": "45x45", "fabric": "suede"},
        price_cents=price_cents,
        stock_qty=stock_qty,
        weight_grams=400,
        height_cm=10,
        width_cm=45,
        length_cm=45,
    )
    db.add(variant)
    db.commit()
    db.refresh(variant)
    return variant


def png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def put_print(storage: LocalStorageAdapter, user_id: uuid.UUID, ext: str = "png") -> str:
    key = f"uploads/prints/{user_id}/{uuid.uuid4()}.{ext}"
    return storage.save(key, png_bytes(), "image/png")


def item(variant: ProductVariant, quantity: int = 1, **extra: Any) -> dict[str, Any]:
    return {
        "product_id": str(variant.product_id),
        "variant_id": str(variant.id),
        "quantity": quantity,
        **extra,
    }


def post_order(
    customer: Customer,
    address: Address,
    items: list[dict[str, Any]],
    shipping_service_code: str = "mock_pac",
    headers: dict[str, str] | None = None,
    **extra: Any,
):
    return customer.client.post(
        "/api/v1/orders",
        json={
            "address_id": str(address.id),
            "shipping_service_code": shipping_service_code,
            "items": items,
            **extra,
        },
        headers=headers,
    )


def stock_of(db: Session, variant: ProductVariant) -> int | None:
    db.expire_all()
    return db.get(ProductVariant, variant.id).stock_qty  # type: ignore[union-attr]


def order_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(Order)) or 0


def mark_order_paid(db: Session, order_id: str) -> None:
    order = db.get(Order, uuid.UUID(order_id))
    assert order is not None
    order.payment_status = PaymentStatus.PAID
    order.fulfillment_status = FulfillmentStatus.PAID_IN_PRODUCTION
    db.commit()


# --------------------------------------------------------------------------- #
# Auth / RBAC / IDOR
# --------------------------------------------------------------------------- #


def test_create_order_requires_auth(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/orders", json={"address_id": str(uuid.uuid4()), "items": []}
    )
    assert resp.status_code == 401


def test_list_orders_requires_auth(client: TestClient) -> None:
    assert client.get("/api/v1/orders").status_code == 401


def test_get_order_requires_auth(client: TestClient) -> None:
    assert client.get(f"/api/v1/orders/{uuid.uuid4()}").status_code == 401


def test_invalid_token_returns_401(client: TestClient) -> None:
    client.cookies.set("access_token", "not-a-jwt")
    from app.core.config import settings

    client.cookies.set(settings.cookie_name, "not-a-jwt")
    assert client.get("/api/v1/orders").status_code == 401


def test_admin_cannot_create_list_or_get_orders(admin_client: TestClient) -> None:
    create = admin_client.post(
        "/api/v1/orders",
        json={
            "address_id": str(uuid.uuid4()),
            "items": [
                {"product_id": str(uuid.uuid4()), "variant_id": str(uuid.uuid4()), "quantity": 1}
            ],
        },
    )
    assert create.status_code == 403
    assert admin_client.get("/api/v1/orders").status_code == 403
    assert admin_client.get(f"/api/v1/orders/{uuid.uuid4()}").status_code == 403


def test_get_other_customers_order_returns_404(
    db: Session, make_customer: Callable[[], Customer]
) -> None:
    owner, intruder = make_customer(), make_customer()
    address = make_address(db, owner.id)
    variant = make_variant(db)
    created = post_order(owner, address, [item(variant)])
    assert created.status_code == 201
    order_id = created.json()["id"]

    resp = intruder.client.get(f"/api/v1/orders/{order_id}")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Order not found"
    assert owner.client.get(f"/api/v1/orders/{order_id}").status_code == 200


def test_list_returns_only_own_orders(
    db: Session, make_customer: Callable[[], Customer]
) -> None:
    a, b = make_customer(), make_customer()
    addr_a, addr_b = make_address(db, a.id), make_address(db, b.id)
    variant = make_variant(db, stock_qty=None)
    id_a = post_order(a, addr_a, [item(variant)]).json()["id"]
    id_b = post_order(b, addr_b, [item(variant)]).json()["id"]

    # Pedidos PENDING não aparecem em Meus Pedidos
    assert a.client.get("/api/v1/orders").json()["items"] == []

    mark_order_paid(db, id_a)
    mark_order_paid(db, id_b)

    body_a = a.client.get("/api/v1/orders").json()
    assert [o["id"] for o in body_a["items"]] == [id_a]
    assert body_a["total"] == 1
    body_b = b.client.get("/api/v1/orders").json()
    assert [o["id"] for o in body_b["items"]] == [id_b]


def test_get_nonexistent_order_returns_404(customer: Customer) -> None:
    assert customer.client.get(f"/api/v1/orders/{uuid.uuid4()}").status_code == 404


def test_get_invalid_uuid_returns_422(customer: Customer) -> None:
    assert customer.client.get("/api/v1/orders/not-a-uuid").status_code == 422


# --------------------------------------------------------------------------- #
# Criação e preço
# --------------------------------------------------------------------------- #


def test_create_ready_made_order_happy_path(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, price_cents=5990, stock_qty=10)

    resp = post_order(customer, address, [item(variant, 3)])
    assert resp.status_code == 201, resp.text
    body = resp.json()

    assert body["subtotal_cents"] == 3 * 5990
    assert body["shipping_cents"] == 1990
    assert body["total_cents"] == 3 * 5990 + 1990
    assert body["shipping_service_code"] == "mock_pac"
    assert body["shipping_service_name"] == "PAC (Mock)"
    assert body["shipping_estimated_days"] == 7
    assert body["payment_status"] == "PENDING"
    assert body["fulfillment_status"] == "PENDING_PAYMENT"
    assert body["paid_at"] is None

    snap = body["shipping_address"]
    assert snap["zip_code"] == "01001-000"
    assert snap["city"] == "Sao Paulo"
    assert snap["state"] == "SP"
    assert snap["address_id"] == str(address.id)

    (line,) = body["items"]
    assert line["product_id"] == str(variant.product_id)
    assert line["variant_id"] == str(variant.id)
    assert line["quantity"] == 3
    assert line["unit_price_cents"] == 5990
    assert line["line_total_cents"] == 3 * 5990
    assert line["sku"] == variant.sku
    assert line["print_mode"] == "ready_made"
    assert line["variant_attributes"] == {"size": "45x45", "fabric": "suede"}
    assert line["custom_file_key"] is None
    assert isinstance(body["total_cents"], int)

    detail = customer.client.get(f"/api/v1/orders/{body['id']}")
    assert detail.status_code == 200
    assert detail.json() == body


@pytest.mark.parametrize(
    "extra_item_field",
    [{"unit_price_cents": 1}, {"price_cents": 1}, {"line_total_cents": 1}],
)
def test_client_supplied_price_in_item_is_rejected(
    db: Session, customer: Customer, extra_item_field: dict[str, int]
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db)
    resp = post_order(customer, address, [item(variant, **extra_item_field)])
    assert resp.status_code == 422
    assert order_count(db) == 0


@pytest.mark.parametrize(
    "extra_field",
    [
        {"total_cents": 1},
        {"subtotal_cents": 1},
        {"shipping_cents": 0},
        {"user_id": "x"},
        {"app_settings": {"storage_backend": "local", "local_storage_dir": "/tmp"}},
    ],
)
def test_client_supplied_totals_are_rejected(
    db: Session, customer: Customer, extra_field: dict[str, Any]
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db)
    resp = post_order(customer, address, [item(variant)], **extra_field)
    assert resp.status_code == 422


def test_create_order_openapi_uses_direct_order_create_body_without_settings() -> None:
    schema = app.openapi()
    order_post = schema["paths"]["/api/v1/orders"]["post"]
    body_schema = order_post["requestBody"]["content"]["application/json"]["schema"]
    assert body_schema == {"$ref": "#/components/schemas/OrderCreate"}
    assert "Settings" not in schema.get("components", {}).get("schemas", {})


def test_price_comes_from_db_multiple_items_and_variants(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    v1 = make_variant(db, price_cents=4990)
    v2 = make_variant(db, price_cents=12345, stock_qty=None)
    v3 = make_variant(db, price_cents=1, product=db.get(Product, v1.product_id))

    resp = post_order(customer, address, [item(v1, 2), item(v2, 1), item(v3, 5)])
    assert resp.status_code == 201, resp.text
    body = resp.json()
    expected = 2 * 4990 + 12345 + 5 * 1
    assert body["subtotal_cents"] == expected
    assert body["shipping_cents"] == 1990
    assert body["total_cents"] == expected + 1990
    # ordem das linhas preservada
    assert [i["variant_id"] for i in body["items"]] == [str(v1.id), str(v2.id), str(v3.id)]


def test_order_item_snapshot_survives_catalog_change(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, price_cents=5000)
    product = db.get(Product, variant.product_id)
    assert product is not None
    original_name, original_sku = product.name, variant.sku

    created = post_order(customer, address, [item(variant, 2)])
    assert created.status_code == 201
    order_id = created.json()["id"]

    product.name = "Nome Novo"
    variant.price_cents = 9999
    variant.sku = "SKU-ALTERADO"
    variant.attributes = {"size": "60x60"}
    db.commit()

    body = customer.client.get(f"/api/v1/orders/{order_id}").json()
    (line,) = body["items"]
    assert line["product_name"] == original_name
    assert line["sku"] == original_sku
    assert line["unit_price_cents"] == 5000
    assert line["variant_attributes"] == {"size": "45x45", "fabric": "suede"}
    assert body["total_cents"] == 10000 + 1990


def test_total_overflow_returns_422(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, price_cents=2_000_000_000, stock_qty=None)
    resp = post_order(customer, address, [item(variant, 2)])
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "order_total_too_large"
    assert order_count(db) == 0


# --------------------------------------------------------------------------- #
# print_mode e custom_file_key
# --------------------------------------------------------------------------- #


def test_ready_made_with_custom_file_key_returns_422(
    db: Session, customer: Customer, storage: LocalStorageAdapter
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, print_mode=PrintMode.READY_MADE)
    key = put_print(storage, customer.id)
    resp = post_order(customer, address, [item(variant, custom_file_key=key)])
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "custom_print_not_supported"
    assert stock_of(db, variant) == 10


def test_custom_without_custom_file_key_returns_422(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, print_mode=PrintMode.CUSTOM)
    resp = post_order(customer, address, [item(variant)])
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "custom_file_key_required"


def test_custom_with_valid_uploaded_key_succeeds(db: Session, customer: Customer) -> None:
    """Fluxo integrado: upload real -> pedido com a chave devolvida."""
    address = make_address(db, customer.id)
    variant = make_variant(db, print_mode=PrintMode.CUSTOM, stock_qty=None)

    upload = customer.client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(variant.product_id)},
        files={"file": ("arte.png", png_bytes(), "image/png")},
    )
    assert upload.status_code == 201, upload.text
    key = upload.json()["file_key"]

    resp = post_order(customer, address, [item(variant, custom_file_key=key)])
    assert resp.status_code == 201, resp.text
    (line,) = resp.json()["items"]
    assert line["custom_file_key"] == key
    assert line["print_mode"] == "custom"


@pytest.mark.parametrize("ext", ["png", "jpg", "webp"])
def test_custom_accepts_all_upload_extensions(
    db: Session, customer: Customer, storage: LocalStorageAdapter, ext: str
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, print_mode=PrintMode.CUSTOM)
    key = put_print(storage, customer.id, ext)
    resp = post_order(customer, address, [item(variant, custom_file_key=key)])
    assert resp.status_code == 201, resp.text


def test_both_with_and_without_key_succeeds(
    db: Session, customer: Customer, storage: LocalStorageAdapter
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, print_mode=PrintMode.BOTH, stock_qty=None)
    key = put_print(storage, customer.id)

    resp = post_order(
        customer, address, [item(variant), item(variant, custom_file_key=key)]
    )
    assert resp.status_code == 201, resp.text
    keys = [i["custom_file_key"] for i in resp.json()["items"]]
    assert keys == [None, key]


MALICIOUS_KEYS = [
    "../etc/passwd",
    "../../{uid}/{u}.png",
    "/uploads/prints/{uid}/{u}.png",
    "uploads/prints/{uid}/../{u}.png",
    "uploads/prints/{uid}/./{u}.png",
    "uploads/prints/{uid}//{u}.png",
    "uploads\\prints\\{uid}\\{u}.png",
    "C:/uploads/prints/{uid}/{u}.png",
    "uploads/prints/{uid}/{u}.png\x00",
    "uploads/prints/{uid}/{u}.gif",
    "uploads/prints/{uid}/{u}.svg",
    "uploads/prints/{uid}/{u}.PNG",
    "uploads/prints/{uid}/{u}.jpeg",
    "uploads/prints/{uid}/{u}.png.exe",
    "uploads/prints/{uid}/not-a-uuid.png",
    "uploads/prints/{uid}/{U}.png",
    "uploads/prints/{uid}/{v1}.png",
    "uploads/other/{uid}/{u}.png",
    "uploads/prints/{u}.png",
    "uploads/prints/{uid}/sub/{u}.png",
    "https://evil.example/{u}.png",
    "s3://bucket/uploads/prints/{uid}/{u}.png",
    " uploads/prints/{uid}/{u}.png",
]


@pytest.mark.parametrize("template", MALICIOUS_KEYS)
def test_malicious_custom_file_keys_return_422(
    db: Session, customer: Customer, template: str
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, print_mode=PrintMode.CUSTOM)
    u = uuid.uuid4()
    key = template.format(uid=customer.id, u=u, U=str(u).upper(), v1=uuid.uuid1())
    resp = post_order(customer, address, [item(variant, custom_file_key=key)])
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "invalid_custom_file_key"
    assert resp.json()["detail"]["item_index"] == 0
    assert order_count(db) == 0


def test_custom_file_key_of_another_user_returns_422(
    db: Session,
    make_customer: Callable[[], Customer],
    storage: LocalStorageAdapter,
) -> None:
    victim, attacker = make_customer(), make_customer()
    victim_key = put_print(storage, victim.id)
    address = make_address(db, attacker.id)
    variant = make_variant(db, print_mode=PrintMode.CUSTOM)

    resp = post_order(attacker, address, [item(variant, custom_file_key=victim_key)])
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_custom_file_key"


def test_custom_file_key_well_formed_but_missing_in_storage_returns_422(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, print_mode=PrintMode.CUSTOM)
    key = f"uploads/prints/{customer.id}/{uuid.uuid4()}.png"
    resp = post_order(customer, address, [item(variant, custom_file_key=key)])
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "custom_file_not_found"
    assert stock_of(db, variant) == 10


def test_error_reports_index_of_offending_item(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    ok = make_variant(db)
    custom = make_variant(db, print_mode=PrintMode.CUSTOM)
    resp = post_order(customer, address, [item(ok), item(custom)])
    assert resp.status_code == 422
    assert resp.json()["detail"]["item_index"] == 1


# --------------------------------------------------------------------------- #
# Referências
# --------------------------------------------------------------------------- #


def test_inactive_product_returns_422(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, active=False)
    resp = post_order(customer, address, [item(variant)])
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "product_unavailable"


def test_unknown_variant_returns_422(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db)
    payload = item(variant)
    payload["variant_id"] = str(uuid.uuid4())
    resp = post_order(customer, address, [payload])
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "product_unavailable"


def test_variant_from_other_product_returns_422(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    v1 = make_variant(db)
    v2 = make_variant(db)
    payload = item(v1)
    payload["product_id"] = str(v2.product_id)
    resp = post_order(customer, address, [payload])
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "product_unavailable"
    assert stock_of(db, v1) == 10


def test_address_of_other_user_returns_422(
    db: Session, make_customer: Callable[[], Customer]
) -> None:
    owner, other = make_customer(), make_customer()
    foreign_address = make_address(db, other.id)
    variant = make_variant(db)
    resp = post_order(owner, foreign_address, [item(variant)])
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_address"
    assert stock_of(db, variant) == 10


def test_nonexistent_address_returns_422(db: Session, customer: Customer) -> None:
    variant = make_variant(db)
    resp = customer.client.post(
        "/api/v1/orders",
        json={
            "address_id": str(uuid.uuid4()),
            "shipping_service_code": "mock_pac",
            "items": [item(variant)],
        },
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_address"


def test_empty_items_returns_422(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    assert post_order(customer, address, []).status_code == 422


def test_too_many_items_returns_422(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=None)
    assert post_order(customer, address, [item(variant)] * 51).status_code == 422


def test_max_items_is_accepted(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=None)
    resp = post_order(customer, address, [item(variant)] * 50)
    assert resp.status_code == 201
    assert len(resp.json()["items"]) == 50


@pytest.mark.parametrize("quantity", [0, -1, 100])
def test_quantity_out_of_range_returns_422(
    db: Session, customer: Customer, quantity: int
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db)
    assert post_order(customer, address, [item(variant, quantity)]).status_code == 422


@pytest.mark.parametrize("quantity", ["2", 2.0, 1.5, True, None])
def test_quantity_must_be_strict_int(
    db: Session, customer: Customer, quantity: Any
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db)
    assert post_order(customer, address, [item(variant, quantity)]).status_code == 422


def test_invalid_uuids_in_body_return_422(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    resp = post_order(
        customer, address, [{"product_id": "x", "variant_id": "y", "quantity": 1}]
    )
    assert resp.status_code == 422


# --------------------------------------------------------------------------- #
# Estoque
# --------------------------------------------------------------------------- #


def test_stock_is_not_decremented_before_payment(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=5)
    assert post_order(customer, address, [item(variant, 3)]).status_code == 201
    assert stock_of(db, variant) == 5


def test_exact_stock_is_accepted(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=2)
    assert post_order(customer, address, [item(variant, 2)]).status_code == 201
    assert stock_of(db, variant) == 2
    resp = post_order(customer, address, [item(variant, 3)])
    assert resp.status_code == 409


def test_insufficient_stock_returns_409_and_nothing_persisted(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=1)
    resp = post_order(customer, address, [item(variant, 2)])
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "insufficient_stock"
    assert detail["variant_id"] == str(variant.id)
    assert detail["requested"] == 2
    assert detail["available"] == 1
    assert stock_of(db, variant) == 1
    assert order_count(db) == 0


def test_duplicate_variant_lines_are_aggregated_for_stock_check(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=3)
    resp = post_order(customer, address, [item(variant, 2), item(variant, 2)])
    assert resp.status_code == 409
    assert resp.json()["detail"]["requested"] == 4
    assert stock_of(db, variant) == 3

    ok = post_order(customer, address, [item(variant, 2), item(variant, 1)])
    assert ok.status_code == 201
    assert stock_of(db, variant) == 3


def test_made_to_order_null_stock_not_decremented(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=None)
    assert post_order(customer, address, [item(variant, 99)]).status_code == 201
    assert stock_of(db, variant) is None


def test_zero_stock_returns_409(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=0)
    assert post_order(customer, address, [item(variant)]).status_code == 409


def test_partial_failure_rolls_back_all_items(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    available = make_variant(db, stock_qty=5)
    sold_out = make_variant(db, stock_qty=0)
    resp = post_order(customer, address, [item(available, 2), item(sold_out, 1)])
    assert resp.status_code == 409
    assert stock_of(db, available) == 5
    assert order_count(db) == 0


# --------------------------------------------------------------------------- #
# Listagem
# --------------------------------------------------------------------------- #


def test_list_orders_newest_first_with_summary(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, price_cents=100, stock_qty=None)
    ids = []
    for n in (1, 2, 3):
        order_id = post_order(customer, address, [item(variant, n)] * n).json()["id"]
        mark_order_paid(db, order_id)
        ids.append(order_id)
    body = customer.client.get("/api/v1/orders").json()
    assert [o["id"] for o in body["items"]] == list(reversed(ids))
    assert body["total"] == 3
    assert body["limit"] == 20
    assert body["offset"] == 0
    newest = body["items"][0]
    assert newest["item_count"] == 3
    assert newest["total_cents"] == 3 * 3 * 100 + 1990
    assert newest["payment_status"] == "PAID"
    assert "items" not in newest


def test_list_pagination_limit_offset_and_total(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=None)
    ids = []
    for _ in range(5):
        order_id = post_order(customer, address, [item(variant)]).json()["id"]
        mark_order_paid(db, order_id)
        ids.append(order_id)
    newest_first = list(reversed(ids))

    page1 = customer.client.get("/api/v1/orders", params={"limit": 2, "offset": 0}).json()
    page2 = customer.client.get("/api/v1/orders", params={"limit": 2, "offset": 2}).json()
    page3 = customer.client.get("/api/v1/orders", params={"limit": 2, "offset": 4}).json()
    beyond = customer.client.get("/api/v1/orders", params={"limit": 2, "offset": 10}).json()

    assert [o["id"] for o in page1["items"]] == newest_first[0:2]
    assert [o["id"] for o in page2["items"]] == newest_first[2:4]
    assert [o["id"] for o in page3["items"]] == newest_first[4:5]
    assert beyond["items"] == []
    assert page1["total"] == page3["total"] == beyond["total"] == 5
    assert page2["limit"] == 2 and page2["offset"] == 2


def test_list_empty_for_new_customer(customer: Customer) -> None:
    body = customer.client.get("/api/v1/orders").json()
    assert body == {"items": [], "total": 0, "limit": 20, "offset": 0}


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"limit": "abc"}]
)
def test_list_query_bounds_return_422(customer: Customer, params: dict[str, Any]) -> None:
    assert customer.client.get("/api/v1/orders", params=params).status_code == 422


def test_list_limit_100_is_accepted(customer: Customer) -> None:
    assert customer.client.get("/api/v1/orders", params={"limit": 100}).status_code == 200


# --------------------------------------------------------------------------- #
# Exclusão de pedidos PENDING abandonados
# --------------------------------------------------------------------------- #


def test_cancel_draft_order_preserves_order_without_touching_stock(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=5)
    created = post_order(customer, address, [item(variant, 2)])
    assert created.status_code == 201
    order_id = created.json()["id"]
    assert stock_of(db, variant) == 5

    deleted = customer.client.delete(f"/api/v1/orders/{order_id}")
    assert deleted.status_code == 204
    assert stock_of(db, variant) == 5
    assert order_count(db) == 1
    assert customer.client.get(f"/api/v1/orders/{order_id}").json()["payment_status"] == "FAILED"
    assert customer.client.delete(f"/api/v1/orders/{order_id}").status_code == 204


def test_delete_other_customers_pending_order_returns_404(
    db: Session, make_customer: Callable[[], Customer]
) -> None:
    owner, intruder = make_customer(), make_customer()
    address = make_address(db, owner.id)
    variant = make_variant(db, stock_qty=5)
    order_id = post_order(owner, address, [item(variant, 1)]).json()["id"]

    assert intruder.client.delete(f"/api/v1/orders/{order_id}").status_code == 404
    assert order_count(db) == 1


def test_delete_paid_order_returns_409(db: Session, customer: Customer) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=5)
    order_id = post_order(customer, address, [item(variant, 1)]).json()["id"]
    mark_order_paid(db, order_id)

    resp = customer.client.delete(f"/api/v1/orders/{order_id}")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "order_not_deletable"
    assert order_count(db) == 1


def test_creating_new_order_preserves_previous_draft_for_same_customer(
    db: Session, customer: Customer
) -> None:
    address = make_address(db, customer.id)
    variant = make_variant(db, stock_qty=5)
    first_id = post_order(customer, address, [item(variant, 1)]).json()["id"]
    second_id = post_order(customer, address, [item(variant, 2)]).json()["id"]

    assert first_id != second_id
    assert order_count(db) == 2
    assert customer.client.get(f"/api/v1/orders/{first_id}").json()["payment_status"] == "PENDING"
    assert customer.client.get(f"/api/v1/orders/{second_id}").status_code == 200
    assert stock_of(db, variant) == 5
