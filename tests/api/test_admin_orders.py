"""Testes HTTP da Etapa 5A: Painel Admin (Pedidos, NF-e, Etiqueta e Downloads)."""

from collections.abc import Callable, Generator
from datetime import UTC, datetime
import io
import itertools
from pathlib import Path
from typing import Any
import uuid

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.main import app
from app.models.address import Address
from app.models.order import FulfillmentStatus, Order, PaymentStatus
from app.models.product import PrintMode, Product, ProductType, ProductVariant
from app.models.shipment_invoice import LabelStatus, NfeStatus, ShipmentAndInvoice
from app.models.user import User
from app.services.invoice import (
    InvoiceError,
    get_invoice_provider,
    get_invoice_provider_dep,
)
from app.services.shipping import ShippingError, get_shipping_provider_dep
from app.services.storage.base import (
    StorageAdapter,
    StorageError,
    StorageObjectNotFoundError,
)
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
def make_customer(db: Session) -> Generator[Callable[[str | None], Customer], None, None]:
    clients: list[TestClient] = []

    def _make(email: str | None = None) -> Customer:
        n = next(_seq)
        client = TestClient(app)
        clients.append(client)
        resolved_email = email or f"cliente{n}.{uuid.uuid4().hex[:8]}@example.com"
        cpf = f"{uuid.uuid4().int % 10**11:011d}"
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "name": f"Cliente {n}",
                "email": resolved_email,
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
        login = client.post(
            "/api/v1/auth/login",
            json={"email": resolved_email, "password": PASSWORD},
        )
        assert login.status_code == 200, login.text
        return Customer(client, user_id, resolved_email)

    yield _make
    for c in clients:
        c.close()


@pytest.fixture
def customer(make_customer: Callable[[str | None], Customer]) -> Customer:
    return make_customer(None)


@pytest.fixture
def admin_client(db: Session) -> Generator[TestClient, None, None]:
    create_admin_user(
        db,
        name="Admin Painel",
        email="admin.panel@example.com",
        password="AdminPassword123!",
        cpf_cnpj="11222333000181",
        phone="11988887777",
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"email": "admin.panel@example.com", "password": "AdminPassword123!"},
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
) -> ProductVariant:
    n = next(_seq)
    product = Product(
        slug=f"almofada-admin-{n}-{uuid.uuid4().hex[:6]}",
        name=f"Almofada Admin {n}",
        product_type=ProductType.ALMOFADA,
        print_mode=print_mode,
        description="Almofada de teste admin.",
        production_days=2,
        active=True,
    )
    db.add(product)
    db.flush()
    variant = ProductVariant(
        product_id=product.id,
        sku=f"SKU-ADM-{uuid.uuid4().hex[:8]}",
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


def make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color=(120, 40, 200)).save(buf, format="PNG")
    return buf.getvalue()


def create_order_for_customer(
    db: Session,
    customer: Customer,
    storage: LocalStorageAdapter,
    *,
    paid: bool = False,
    with_custom_print: bool = False,
) -> dict[str, Any]:
    address = make_address(db, customer.id)
    ready_variant = make_variant(db, print_mode=PrintMode.READY_MADE, stock_qty=None)
    order_items: list[dict[str, Any]] = [
        {
            "product_id": str(ready_variant.product_id),
            "variant_id": str(ready_variant.id),
            "quantity": 1,
        }
    ]
    if with_custom_print:
        custom_variant = make_variant(db, print_mode=PrintMode.CUSTOM, stock_qty=None)
        key = f"uploads/prints/{customer.id}/{uuid.uuid4()}.png"
        storage.save(key, make_png_bytes(), "image/png")
        order_items.append(
            {
                "product_id": str(custom_variant.product_id),
                "variant_id": str(custom_variant.id),
                "quantity": 2,
                "custom_file_key": key,
            }
        )

    created = customer.client.post(
        "/api/v1/orders",
        json={
            "address_id": str(address.id),
            "shipping_service_code": "mock_pac",
            "items": order_items,
        },
    )
    assert created.status_code == 201, created.text
    order_body = created.json()

    if paid:
        checkout = customer.client.post(f"/api/v1/orders/{order_body['id']}/checkout")
        assert checkout.status_code == 200, checkout.text
        approve = customer.client.post(f"/api/v1/dev/mock-payments/{order_body['id']}/approve")
        assert approve.status_code == 200, approve.text

    return order_body


# --------------------------------------------------------------------------- #
# RBAC (401 / 403) em todos os 8 endpoints
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/v1/admin/orders", None),
        ("GET", f"/api/v1/admin/orders/{uuid.uuid4()}", None),
        ("POST", f"/api/v1/admin/orders/{uuid.uuid4()}/issue-nfe", None),
        ("POST", f"/api/v1/admin/orders/{uuid.uuid4()}/create-label", None),
        (
            "PATCH",
            f"/api/v1/admin/orders/{uuid.uuid4()}/fulfillment",
            {"fulfillment_status": "READY_TO_SHIP"},
        ),
        ("GET", f"/api/v1/admin/orders/{uuid.uuid4()}/nfe-pdf", None),
        ("GET", f"/api/v1/admin/orders/{uuid.uuid4()}/label-pdf", None),
        ("GET", f"/api/v1/admin/orders/{uuid.uuid4()}/items/{uuid.uuid4()}/print", None),
    ],
)
def test_admin_endpoints_require_auth_and_admin_role(
    client: TestClient,
    customer: Customer,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    anon_resp = client.request(method, path, json=body)
    assert anon_resp.status_code == 401

    cust_resp = customer.client.request(method, path, json=body)
    assert cust_resp.status_code == 403


# --------------------------------------------------------------------------- #
# Listagem, paginação, filtros e detalhe
# --------------------------------------------------------------------------- #


def test_list_admin_orders_filters_and_pagination(
    db: Session,
    admin_client: TestClient,
    make_customer: Callable[[str | None], Customer],
    storage: LocalStorageAdapter,
) -> None:
    alice = make_customer("alice.almofadas@example.com")
    bob = make_customer("bob.xuxao@example.com")

    order_alice_pending = create_order_for_customer(db, alice, storage, paid=False)
    order_bob_paid = create_order_for_customer(
        db, bob, storage, paid=True, with_custom_print=True
    )
    order_alice_paid = create_order_for_customer(db, alice, storage, paid=True)

    # Listagem padrão oculta pedidos PENDING abandonados (newest first)
    all_resp = admin_client.get("/api/v1/admin/orders")
    assert all_resp.status_code == 200
    all_body = all_resp.json()
    assert all_body["total"] == 2
    assert [o["id"] for o in all_body["items"]] == [
        order_alice_paid["id"],
        order_bob_paid["id"],
    ]

    # Paginação
    page = admin_client.get("/api/v1/admin/orders", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 2
    assert [o["id"] for o in page["items"]] == [order_bob_paid["id"]]
    assert page["items"][0]["has_custom_items"] is True
    assert page["items"][0]["item_count"] == 3

    # Filtro por payment_status e fulfillment_status
    paid_resp = admin_client.get(
        "/api/v1/admin/orders",
        params={"payment_status": "PAID", "fulfillment_status": "PAID_IN_PRODUCTION"},
    ).json()
    assert paid_resp["total"] == 2

    # Busca q por e-mail (substring case-insensitive)
    by_email = admin_client.get("/api/v1/admin/orders", params={"q": "BOB.XUXAO"}).json()
    assert by_email["total"] == 1
    assert by_email["items"][0]["id"] == order_bob_paid["id"]

    # Busca q por UUID exato
    by_id = admin_client.get(
        "/api/v1/admin/orders", params={"q": order_alice_paid["id"]}
    ).json()
    assert by_id["total"] == 1
    assert by_id["items"][0]["id"] == order_alice_paid["id"]


def test_get_admin_order_detail_includes_customer_items_and_hides_raw_storage_keys(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    order = create_order_for_customer(
        db, customer, storage, paid=True, with_custom_print=True
    )

    resp = admin_client.get(f"/api/v1/admin/orders/{order['id']}")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["id"] == order["id"]
    assert body["customer"]["email"] == customer.email
    assert body["customer"]["id"] == str(customer.id)
    assert body["shipping_address"]["city"] == "Sao Paulo"
    assert body["shipping_service_code"] == "mock_pac"
    assert len(body["items"]) == 2
    assert body["items"][1]["custom_file_key"] is not None
    assert body["shipment_and_invoice"] is None

    # Após emitir NF-e, expõe apenas has_nfe_pdf sem expor nfe_pdf_url crua
    nfe_resp = admin_client.post(f"/api/v1/admin/orders/{order['id']}/issue-nfe")
    assert nfe_resp.status_code == 200, nfe_resp.text
    detail_after = admin_client.get(f"/api/v1/admin/orders/{order['id']}").json()
    si = detail_after["shipment_and_invoice"]
    assert si["has_nfe_pdf"] is True
    assert si["has_label_pdf"] is False
    assert "nfe_pdf_url" not in si
    assert "label_pdf_url" not in si


def test_get_nonexistent_admin_order_returns_404(admin_client: TestClient) -> None:
    resp = admin_client.get(f"/api/v1/admin/orders/{uuid.uuid4()}")
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "order_not_found"


# --------------------------------------------------------------------------- #
# Emissão de NF-e (validação, idempotência, erro e limpeza de last_error)
# --------------------------------------------------------------------------- #


def test_issue_nfe_requires_paid_order(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    order = create_order_for_customer(db, customer, storage, paid=False)
    resp = admin_client.post(f"/api/v1/admin/orders/{order['id']}/issue-nfe")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "order_not_paid"


@pytest.mark.parametrize("endpoint", ["issue-nfe", "create-label"])
def test_paid_order_with_fulfillment_hold_cannot_issue_documents(
    db: Session, admin_client: TestClient, customer: Customer, storage: LocalStorageAdapter, endpoint: str
) -> None:
    order = create_order_for_customer(db, customer, storage, paid=True)
    model = db.get(Order, uuid.UUID(order["id"]))
    assert model is not None
    model.fulfillment_status = FulfillmentStatus.ERROR
    db.commit()

    response = admin_client.post(f"/api/v1/admin/orders/{order['id']}/{endpoint}")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "order_fulfillment_on_hold"


def test_issue_nfe_success_and_idempotency(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    order = create_order_for_customer(db, customer, storage, paid=True)

    first = admin_client.post(f"/api/v1/admin/orders/{order['id']}/issue-nfe")
    assert first.status_code == 200, first.text
    body1 = first.json()
    assert body1["nfe_status"] == "AUTHORIZED"
    assert len(body1["nfe_key"]) == 44
    assert body1["nfe_key"].isdigit()
    assert body1["bling_order_id"].startswith("MOCK-BLING-")
    assert body1["has_nfe_pdf"] is True
    assert body1["last_error"] is None

    # Segunda chamada deve ser idempotente e não re-invocar o provider
    class FailingInvoiceProvider:
        def issue_nfe(self, *_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("Provider não deveria ser chamado em chamada idempotente")

    app.dependency_overrides[get_invoice_provider_dep] = lambda: FailingInvoiceProvider()
    try:
        second = admin_client.post(f"/api/v1/admin/orders/{order['id']}/issue-nfe")
    finally:
        app.dependency_overrides.pop(get_invoice_provider_dep, None)

    assert second.status_code == 200, second.text
    body2 = second.json()
    assert body2["nfe_key"] == body1["nfe_key"]
    assert body2["bling_order_id"] == body1["bling_order_id"]


def test_issue_nfe_provider_failure_records_error_and_retry_clears_last_error(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    order = create_order_for_customer(db, customer, storage, paid=True)

    class BrokenInvoiceProvider:
        def issue_nfe(self, *_args: Any, **_kwargs: Any) -> Any:
            raise InvoiceError("Bling timeout")

    app.dependency_overrides[get_invoice_provider_dep] = lambda: BrokenInvoiceProvider()
    try:
        failed = admin_client.post(f"/api/v1/admin/orders/{order['id']}/issue-nfe")
    finally:
        app.dependency_overrides.pop(get_invoice_provider_dep, None)

    assert failed.status_code == 503
    assert failed.json()["detail"]["code"] == "invoice_provider_unavailable"

    detail_failed = admin_client.get(f"/api/v1/admin/orders/{order['id']}").json()
    assert detail_failed["shipment_and_invoice"]["nfe_status"] == "REJECTED"
    assert detail_failed["shipment_and_invoice"]["last_error"] == "Bling timeout"

    # Retry com provider normal deve autorizar e limpar last_error = None
    recovered = admin_client.post(f"/api/v1/admin/orders/{order['id']}/issue-nfe")
    assert recovered.status_code == 200, recovered.text
    body = recovered.json()
    assert body["nfe_status"] == "AUTHORIZED"
    assert body["last_error"] is None


# --------------------------------------------------------------------------- #
# Criação de Etiqueta (pré-condições, idempotência, erro e limpeza de last_error)
# --------------------------------------------------------------------------- #


def test_create_label_requires_paid_and_authorized_nfe(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    pending_order = create_order_for_customer(db, customer, storage, paid=False)
    resp_pending = admin_client.post(
        f"/api/v1/admin/orders/{pending_order['id']}/create-label"
    )
    assert resp_pending.status_code == 409
    assert resp_pending.json()["detail"]["code"] == "order_not_paid"

    paid_no_nfe = create_order_for_customer(db, customer, storage, paid=True)
    resp_no_nfe = admin_client.post(
        f"/api/v1/admin/orders/{paid_no_nfe['id']}/create-label"
    )
    assert resp_no_nfe.status_code == 409
    assert resp_no_nfe.json()["detail"]["code"] == "nfe_required_for_label"


def test_create_label_success_idempotency_and_error_recovery(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    order = create_order_for_customer(db, customer, storage, paid=True)
    assert admin_client.post(f"/api/v1/admin/orders/{order['id']}/issue-nfe").status_code == 200

    # Falha simulada no shipping provider -> 503 + FAILED + last_error
    class BrokenShippingProvider:
        def quote_shipping(self, *_args: Any, **_kwargs: Any) -> list[Any]:
            return []

        def create_label(self, *_args: Any, **_kwargs: Any) -> Any:
            raise ShippingError("Carrier API offline")

    app.dependency_overrides[get_shipping_provider_dep] = lambda: BrokenShippingProvider()
    try:
        failed = admin_client.post(f"/api/v1/admin/orders/{order['id']}/create-label")
    finally:
        app.dependency_overrides.pop(get_shipping_provider_dep, None)

    assert failed.status_code == 503
    assert failed.json()["detail"]["code"] == "shipping_provider_unavailable"
    detail_failed = admin_client.get(f"/api/v1/admin/orders/{order['id']}").json()
    assert detail_failed["shipment_and_invoice"]["label_status"] == "FAILED"
    assert detail_failed["shipment_and_invoice"]["last_error"] == "Carrier API offline"

    # Retry bem-sucedido limpa last_error = None
    first = admin_client.post(f"/api/v1/admin/orders/{order['id']}/create-label")
    assert first.status_code == 200, first.text
    body1 = first.json()
    assert body1["label_status"] == "CREATED"
    assert body1["tracking_code"].startswith("MOCK")
    assert body1["has_label_pdf"] is True
    assert body1["last_error"] is None

    # Idempotência na segunda chamada
    app.dependency_overrides[get_shipping_provider_dep] = lambda: BrokenShippingProvider()
    try:
        second = admin_client.post(f"/api/v1/admin/orders/{order['id']}/create-label")
    finally:
        app.dependency_overrides.pop(get_shipping_provider_dep, None)

    assert second.status_code == 200
    assert second.json()["tracking_code"] == body1["tracking_code"]


# --------------------------------------------------------------------------- #
# Máquina de estados de fulfillment
# --------------------------------------------------------------------------- #


def test_manual_tracking_is_admin_only_atomic_and_audited(
    db: Session, customer: Customer, admin_client: TestClient, storage: LocalStorageAdapter
) -> None:
    order = create_order_for_customer(db, customer, storage, paid=True)
    path = f"/api/v1/admin/orders/{order['id']}"
    url = path + "/fulfillment"
    body = {"fulfillment_status": "SHIPPED", "tracking_code": " BR123456789BR ",
            "tracking_carrier": "Correios"}
    assert customer.client.patch(url, json=body).status_code == 403
    assert admin_client.patch(url, json=body).status_code == 409
    ready = {"fulfillment_status": "READY_TO_SHIP"}
    assert admin_client.patch(url, json={**body, **ready}).status_code == 422
    assert admin_client.patch(url, json=ready).status_code == 200
    for invalid in (" ", "A\nB", "x" * 121):
        assert admin_client.patch(url, json={**body, "tracking_code": invalid}).status_code == 422
    response = admin_client.patch(url, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["fulfillment_status"] == "SHIPPED"
    record = response.json()["shipment_and_invoice"]
    assert record["tracking_code"] == "BR123456789BR"
    assert record["tracking_carrier"] == "Correios"
    assert record["manual_tracking_by"] and record["manual_tracking_at"]
    assert record["shipping_provider"] == "manual"
    assert not record["has_label_pdf"]
    assert admin_client.patch(url, json=body).status_code == 409
    assert admin_client.post(path + "/issue-nfe").status_code == 200
    assert admin_client.post(path + "/create-label").status_code == 409
    saved = admin_client.get(path).json()["shipment_and_invoice"]
    assert saved["tracking_code"] == record["tracking_code"]
    assert saved["manual_tracking_at"] == record["manual_tracking_at"]


def test_fulfillment_state_machine_and_tracking_requirement(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    pending = create_order_for_customer(db, customer, storage, paid=False)
    resp_pending = admin_client.patch(
        f"/api/v1/admin/orders/{pending['id']}/fulfillment",
        json={"fulfillment_status": "READY_TO_SHIP"},
    )
    assert resp_pending.status_code == 409
    assert resp_pending.json()["detail"]["code"] == "order_not_paid"

    order = create_order_for_customer(db, customer, storage, paid=True)
    oid = order["id"]

    # Campo extra deve ser rejeitado (extra="forbid")
    extra_resp = admin_client.patch(
        f"/api/v1/admin/orders/{oid}/fulfillment",
        json={"fulfillment_status": "READY_TO_SHIP", "unexpected": True},
    )
    assert extra_resp.status_code == 422

    # Pular etapa (PAID_IN_PRODUCTION -> SHIPPED) deve falhar
    skip_resp = admin_client.patch(
        f"/api/v1/admin/orders/{oid}/fulfillment",
        json={"fulfillment_status": "SHIPPED"},
    )
    assert skip_resp.status_code == 409
    assert skip_resp.json()["detail"]["code"] == "invalid_fulfillment_transition"

    # PAID_IN_PRODUCTION -> READY_TO_SHIP
    ready = admin_client.patch(
        f"/api/v1/admin/orders/{oid}/fulfillment",
        json={"fulfillment_status": "READY_TO_SHIP"},
    )
    assert ready.status_code == 200
    assert ready.json()["fulfillment_status"] == "READY_TO_SHIP"

    # READY_TO_SHIP -> SHIPPED sem tracking_code deve falhar
    no_track = admin_client.patch(
        f"/api/v1/admin/orders/{oid}/fulfillment",
        json={"fulfillment_status": "SHIPPED"},
    )
    assert no_track.status_code == 409
    assert no_track.json()["detail"]["code"] == "tracking_code_required"

    # Emitir NF-e e etiqueta para obter tracking_code
    assert admin_client.post(f"/api/v1/admin/orders/{oid}/issue-nfe").status_code == 200
    assert admin_client.post(f"/api/v1/admin/orders/{oid}/create-label").status_code == 200

    # READY_TO_SHIP -> SHIPPED agora funciona
    conflict = admin_client.patch(
        f"/api/v1/admin/orders/{oid}/fulfillment",
        json={"fulfillment_status": "SHIPPED", "tracking_code": "OTHER"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "tracking_already_registered"
    shipped = admin_client.patch(
        f"/api/v1/admin/orders/{oid}/fulfillment",
        json={"fulfillment_status": "SHIPPED"},
    )
    assert shipped.status_code == 200
    assert shipped.json()["fulfillment_status"] == "SHIPPED"

    notifications = shipped.json()["email_deliveries"]
    assert [row["template_name"] for row in notifications] == ["order_shipped", "order_paid"]
    assert notifications[0]["status"] == "SENT"
    assert notifications[0]["idempotency_key"].endswith(shipped.json()["shipment_and_invoice"]["tracking_code"])

    # Regressão (SHIPPED -> READY_TO_SHIP) deve falhar
    regress = admin_client.patch(
        f"/api/v1/admin/orders/{oid}/fulfillment",
        json={"fulfillment_status": "READY_TO_SHIP"},
    )
    assert regress.status_code == 409
    assert regress.json()["detail"]["code"] == "invalid_fulfillment_transition"

    # SHIPPED -> DELIVERED
    delivered = admin_client.patch(
        f"/api/v1/admin/orders/{oid}/fulfillment",
        json={"fulfillment_status": "DELIVERED"},
    )
    assert delivered.status_code == 200
    assert delivered.json()["fulfillment_status"] == "DELIVERED"


# --------------------------------------------------------------------------- #
# Downloads seguros (DANFE, Etiqueta e Estampa Personalizada)
# --------------------------------------------------------------------------- #


def test_download_nfe_and_label_pdfs(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    order = create_order_for_customer(db, customer, storage, paid=True)
    oid = order["id"]

    # Antes de emitir -> 404
    assert admin_client.get(f"/api/v1/admin/orders/{oid}/nfe-pdf").status_code == 404
    assert admin_client.get(f"/api/v1/admin/orders/{oid}/label-pdf").status_code == 404

    assert admin_client.post(f"/api/v1/admin/orders/{oid}/issue-nfe").status_code == 200
    assert admin_client.post(f"/api/v1/admin/orders/{oid}/create-label").status_code == 200

    nfe_pdf = admin_client.get(f"/api/v1/admin/orders/{oid}/nfe-pdf")
    assert nfe_pdf.status_code == 200
    assert nfe_pdf.headers["content-type"] == "application/pdf"
    assert nfe_pdf.headers["cache-control"] == "no-store"
    assert nfe_pdf.headers["x-content-type-options"] == "nosniff"
    assert nfe_pdf.content.startswith(b"%PDF-1.4\n")
    assert b"%%EOF" in nfe_pdf.content

    label_pdf = admin_client.get(f"/api/v1/admin/orders/{oid}/label-pdf")
    assert label_pdf.status_code == 200
    assert label_pdf.headers["content-type"] == "application/pdf"
    assert label_pdf.headers["cache-control"] == "no-store"
    assert label_pdf.headers["x-content-type-options"] == "nosniff"
    assert label_pdf.content.startswith(b"%PDF-1.4\n")
    assert b"%%EOF" in label_pdf.content

    # Se o arquivo for removido do storage -> 404
    storage.delete(f"documents/nfe/{oid}.pdf")
    missing = admin_client.get(f"/api/v1/admin/orders/{oid}/nfe-pdf")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "document_not_found"


def test_download_custom_print_and_missing_cases(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    order1 = create_order_for_customer(
        db, customer, storage, paid=True, with_custom_print=True
    )
    order2 = create_order_for_customer(db, customer, storage, paid=True)

    ready_item = order1["items"][0]
    custom_item = order1["items"][1]

    # Estampa pronta (sem custom_file_key) -> 404
    ready_resp = admin_client.get(
        f"/api/v1/admin/orders/{order1['id']}/items/{ready_item['id']}/print"
    )
    assert ready_resp.status_code == 404
    assert ready_resp.json()["detail"]["code"] == "custom_print_not_found"

    # Item de outro pedido -> 404
    cross_resp = admin_client.get(
        f"/api/v1/admin/orders/{order2['id']}/items/{custom_item['id']}/print"
    )
    assert cross_resp.status_code == 404
    assert cross_resp.json()["detail"]["code"] == "order_item_not_found"

    # Item customizado válido -> 200 + image/png + bytes originais
    print_resp = admin_client.get(
        f"/api/v1/admin/orders/{order1['id']}/items/{custom_item['id']}/print"
    )
    assert print_resp.status_code == 200
    assert print_resp.headers["content-type"] == "image/png"
    assert print_resp.headers["cache-control"] == "no-store"
    assert print_resp.headers["x-content-type-options"] == "nosniff"
    assert "attachment;" in print_resp.headers["content-disposition"]
    assert print_resp.content.startswith(b"\x89PNG\r\n\x1a\n")

    # Se o arquivo sumir do storage -> 404
    storage.delete(custom_item["custom_file_key"])
    gone_resp = admin_client.get(
        f"/api/v1/admin/orders/{order1['id']}/items/{custom_item['id']}/print"
    )
    assert gone_resp.status_code == 404
    assert gone_resp.json()["detail"]["code"] == "custom_print_not_found"


def test_issue_nfe_with_bling_provider_persists_rejected_and_returns_503(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    order = create_order_for_customer(db, customer, storage, paid=True)
    bling_cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="development",
        jwt_secret_key="a-very-long-random-test-secret-key-with-high-entropy-123456",
        cookie_secure=False,
        invoice_provider="bling",
    )
    app.dependency_overrides[get_invoice_provider_dep] = lambda: get_invoice_provider(
        bling_cfg, storage=storage
    )
    try:
        resp = admin_client.post(f"/api/v1/admin/orders/{order['id']}/issue-nfe")
    finally:
        app.dependency_overrides.pop(get_invoice_provider_dep, None)

    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "invoice_provider_unavailable"

    detail = admin_client.get(f"/api/v1/admin/orders/{order['id']}").json()
    si = detail["shipment_and_invoice"]
    assert si["nfe_status"] == "REJECTED"
    assert si["last_error"] == "Integração Bling API v3 ainda não configurada."


def test_storage_save_failure_persists_error_on_issue_nfe_and_create_label(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    order = create_order_for_customer(db, customer, storage, paid=True)

    class FailingSaveStorage(StorageAdapter):
        def save(self, file_key: str, data: bytes, content_type: str) -> str:
            raise StorageError("Disk full")

        def exists(self, file_key: str) -> bool:
            return storage.exists(file_key)

        def read(self, file_key: str) -> bytes:
            return storage.read(file_key)

        def delete(self, file_key: str) -> None:
            storage.delete(file_key)

    # Falha de storage.save() em issue-nfe -> 503 + REJECTED + last_error
    app.dependency_overrides[get_storage_adapter_dep] = lambda: FailingSaveStorage()
    try:
        nfe_fail = admin_client.post(f"/api/v1/admin/orders/{order['id']}/issue-nfe")
    finally:
        app.dependency_overrides[get_storage_adapter_dep] = lambda: storage

    assert nfe_fail.status_code == 503
    assert nfe_fail.json()["detail"]["code"] == "invoice_provider_unavailable"
    detail_nfe = admin_client.get(f"/api/v1/admin/orders/{order['id']}").json()
    assert detail_nfe["shipment_and_invoice"]["nfe_status"] == "REJECTED"
    assert detail_nfe["shipment_and_invoice"]["last_error"] == "Disk full"

    # Autoriza NF-e normalmente para testar falha de storage.save() em create-label
    assert admin_client.post(f"/api/v1/admin/orders/{order['id']}/issue-nfe").status_code == 200

    app.dependency_overrides[get_storage_adapter_dep] = lambda: FailingSaveStorage()
    try:
        label_fail = admin_client.post(f"/api/v1/admin/orders/{order['id']}/create-label")
    finally:
        app.dependency_overrides[get_storage_adapter_dep] = lambda: storage

    assert label_fail.status_code == 503
    assert label_fail.json()["detail"]["code"] == "shipping_provider_unavailable"
    detail_label = admin_client.get(f"/api/v1/admin/orders/{order['id']}").json()
    assert detail_label["shipment_and_invoice"]["label_status"] == "FAILED"
    assert detail_label["shipment_and_invoice"]["last_error"] == "Disk full"


def test_downloads_read_directly_without_exists_and_map_storage_errors(
    db: Session,
    admin_client: TestClient,
    customer: Customer,
    storage: LocalStorageAdapter,
) -> None:
    order = create_order_for_customer(
        db, customer, storage, paid=True, with_custom_print=True
    )
    oid = order["id"]
    custom_item_id = order["items"][1]["id"]
    assert admin_client.post(f"/api/v1/admin/orders/{oid}/issue-nfe").status_code == 200
    assert admin_client.post(f"/api/v1/admin/orders/{oid}/create-label").status_code == 200

    class DirectReadMissingStorage(StorageAdapter):
        def save(self, file_key: str, data: bytes, content_type: str) -> str:
            raise NotImplementedError

        def exists(self, file_key: str) -> bool:
            raise AssertionError("exists() não deve ser chamado nos downloads")

        def read(self, file_key: str) -> bytes:
            raise StorageObjectNotFoundError(f"missing: {file_key}")

        def delete(self, file_key: str) -> None:
            raise NotImplementedError

    app.dependency_overrides[get_storage_adapter_dep] = lambda: DirectReadMissingStorage()
    try:
        nfe_404 = admin_client.get(f"/api/v1/admin/orders/{oid}/nfe-pdf")
        label_404 = admin_client.get(f"/api/v1/admin/orders/{oid}/label-pdf")
        print_404 = admin_client.get(
            f"/api/v1/admin/orders/{oid}/items/{custom_item_id}/print"
        )
    finally:
        app.dependency_overrides[get_storage_adapter_dep] = lambda: storage

    assert nfe_404.status_code == 404
    assert nfe_404.json()["detail"]["code"] == "document_not_found"
    assert label_404.status_code == 404
    assert label_404.json()["detail"]["code"] == "document_not_found"
    assert print_404.status_code == 404
    assert print_404.json()["detail"]["code"] == "custom_print_not_found"

    class BrokenReadStorage(StorageAdapter):
        def save(self, file_key: str, data: bytes, content_type: str) -> str:
            raise NotImplementedError

        def exists(self, file_key: str) -> bool:
            raise AssertionError("exists() não deve ser chamado nos downloads")

        def read(self, file_key: str) -> bytes:
            raise StorageError("R2 unavailable")

        def delete(self, file_key: str) -> None:
            raise NotImplementedError

    app.dependency_overrides[get_storage_adapter_dep] = lambda: BrokenReadStorage()
    try:
        nfe_503 = admin_client.get(f"/api/v1/admin/orders/{oid}/nfe-pdf")
    finally:
        app.dependency_overrides[get_storage_adapter_dep] = lambda: storage

    assert nfe_503.status_code == 503
    assert nfe_503.json()["detail"]["code"] == "storage_unavailable"
