import uuid

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.order import FulfillmentStatus, Order, OrderItem, PaymentStatus
from app.models.product import PrintMode
from app.models.user import User
from scripts.create_admin import create_admin_user

CUSTOMER_PAYLOAD = {
    "name": "Joao Cliente",
    "email": "cliente@example.com",
    "password": "CustomerPassword123!",
    "cpf_cnpj": "98765432100",
    "phone": "11977776666",
}

PRODUCT_PAYLOAD = {
    "slug": "almofada-floral-45x45",
    "name": "Almofada Floral 45x45",
    "product_type": "almofada",
    "print_mode": "both",
    "description": "Almofada com estampa floral pronta ou personalizada.",
    "customization_schema": {"allow_image_upload": True, "max_mb": 10},
    "production_days": 3,
    "active": True,
}

VARIANT_ON_DEMAND_PAYLOAD = {
    "sku": "ALM-FLR-45-ONDEMAND",
    "attributes": {
        "tamanho": "45x45",
        "tecido": "microfibra",
        "com_enchimento": True,
        "estampa": "floral-01",
    },
    "price_cents": 5990,
    "stock_qty": None,
    "weight_grams": 450,
    "height_cm": 15,
    "width_cm": 45,
    "length_cm": 45,
}

VARIANT_ZERO_STOCK_PAYLOAD = {
    "sku": "ALM-FLR-45-ZERO",
    "attributes": {
        "tamanho": "45x45",
        "tecido": "linho",
        "com_enchimento": False,
        "estampa": "floral-02",
    },
    "price_cents": 4500,
    "stock_qty": 0,
    "weight_grams": 200,
    "height_cm": 5,
    "width_cm": 45,
    "length_cm": 45,
}


def _login_as_admin(client: TestClient, db: Session) -> User:
    admin = create_admin_user(
        db,
        name="Admin Catalogo",
        email="admin@catalogo.com",
        password="AdminPassword123!",
        cpf_cnpj="12345678000199",
        phone="11988887777",
    )
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@catalogo.com", "password": "AdminPassword123!"},
    )
    assert resp.status_code == 200
    return admin


def _login_as_customer(client: TestClient) -> dict:
    reg = client.post("/api/v1/auth/register", json=CUSTOMER_PAYLOAD)
    assert reg.status_code == 201
    resp = client.post(
        "/api/v1/auth/login",
        json={
            "email": CUSTOMER_PAYLOAD["email"],
            "password": CUSTOMER_PAYLOAD["password"],
        },
    )
    assert resp.status_code == 200
    return reg.json()


def test_rbac_blocks_unauthenticated_and_customer_on_admin_routes(
    client: TestClient,
) -> None:
    fake_id = str(uuid.uuid4())

    # Unauthenticated -> 401
    assert client.post("/api/v1/admin/products", json=PRODUCT_PAYLOAD).status_code == 401
    assert client.patch(f"/api/v1/admin/products/{fake_id}", json={"name": "X"}).status_code == 401
    assert client.delete(f"/api/v1/admin/products/{fake_id}").status_code == 401
    assert (
        client.post(
            f"/api/v1/admin/products/{fake_id}/variants",
            json=VARIANT_ON_DEMAND_PAYLOAD,
        ).status_code
        == 401
    )
    assert client.patch(f"/api/v1/admin/variants/{fake_id}", json={"price_cents": 100}).status_code == 401
    assert client.delete(f"/api/v1/admin/variants/{fake_id}").status_code == 401

    # Authenticated customer -> 403
    _login_as_customer(client)
    assert client.post("/api/v1/admin/products", json=PRODUCT_PAYLOAD).status_code == 403
    assert client.patch(f"/api/v1/admin/products/{fake_id}", json={"name": "X"}).status_code == 403
    assert client.delete(f"/api/v1/admin/products/{fake_id}").status_code == 403
    assert (
        client.post(
            f"/api/v1/admin/products/{fake_id}/variants",
            json=VARIANT_ON_DEMAND_PAYLOAD,
        ).status_code
        == 403
    )
    assert client.patch(f"/api/v1/admin/variants/{fake_id}", json={"price_cents": 100}).status_code == 403
    assert client.delete(f"/api/v1/admin/variants/{fake_id}").status_code == 403


def test_full_catalog_crud_and_constraints(client: TestClient, db: Session) -> None:
    admin = _login_as_admin(client, db)

    # Create product
    create_resp = client.post("/api/v1/admin/products", json=PRODUCT_PAYLOAD)
    assert create_resp.status_code == 201
    product = create_resp.json()
    product_id = product["id"]
    assert product["slug"] == PRODUCT_PAYLOAD["slug"]
    assert product["active"] is True

    # Reject duplicate slug
    dup_slug = client.post("/api/v1/admin/products", json=PRODUCT_PAYLOAD)
    assert dup_slug.status_code == 409

    # Create variants: stock_qty=None (sob encomenda) vs stock_qty=0 (esgotado)
    v1_resp = client.post(
        f"/api/v1/admin/products/{product_id}/variants",
        json=VARIANT_ON_DEMAND_PAYLOAD,
    )
    assert v1_resp.status_code == 201
    v1 = v1_resp.json()
    assert v1["stock_qty"] is None
    assert v1["price_cents"] == 5990

    v2_resp = client.post(
        f"/api/v1/admin/products/{product_id}/variants",
        json=VARIANT_ZERO_STOCK_PAYLOAD,
    )
    assert v2_resp.status_code == 201
    v2 = v2_resp.json()
    assert v2["stock_qty"] == 0
    assert v2["stock_qty"] is not None

    # Reject duplicate SKU
    dup_sku = client.post(
        f"/api/v1/admin/products/{product_id}/variants",
        json=VARIANT_ON_DEMAND_PAYLOAD,
    )
    assert dup_sku.status_code == 409

    # Public catalog lists active product with both variants
    list_resp = client.get("/api/v1/products")
    assert list_resp.status_code == 200
    products_list = list_resp.json()
    assert len(products_list) == 1
    assert len(products_list[0]["variants"]) == 2

    # Public detail by slug
    detail_resp = client.get(f"/api/v1/products/{PRODUCT_PAYLOAD['slug']}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["id"] == product_id
    assert len(detail_resp.json()["variants"]) == 2

    # Update product
    patch_prod = client.patch(
        f"/api/v1/admin/products/{product_id}",
        json={"name": "Almofada Floral Premium 45x45", "production_days": 5},
    )
    assert patch_prod.status_code == 200
    assert patch_prod.json()["name"] == "Almofada Floral Premium 45x45"
    assert patch_prod.json()["production_days"] == 5

    # Update variant: toggle stock_qty 0 -> None and None -> 10
    patch_v2 = client.patch(
        f"/api/v1/admin/variants/{v2['id']}",
        json={"stock_qty": None, "price_cents": 4800},
    )
    assert patch_v2.status_code == 200
    assert patch_v2.json()["stock_qty"] is None
    assert patch_v2.json()["price_cents"] == 4800

    patch_v1 = client.patch(
        f"/api/v1/admin/variants/{v1['id']}",
        json={"stock_qty": 0},
    )
    assert patch_v1.status_code == 200
    assert patch_v1.json()["stock_qty"] == 0

    # Soft-deactivate variant NOT referenced in order_items -> 204, preserved in DB with active=False
    del_v2 = client.delete(f"/api/v1/admin/variants/{v2['id']}")
    assert del_v2.status_code == 204
    db.expire_all()
    v2_row = db.get(ProductVariantModel, uuid.UUID(v2["id"]))
    assert v2_row is not None
    assert v2_row.active is False

    # Reference v1 in an order_item -> soft-deactivate still succeeds (204) preserving order history
    order = Order(
        user_id=admin.id,
        shipping_address_snapshot={"zip_code": "01001-000", "city": "Sao Paulo"},
        subtotal_cents=5990,
        shipping_cents=1500,
        total_cents=7490,
        payment_status=PaymentStatus.PENDING,
        fulfillment_status=FulfillmentStatus.PENDING_PAYMENT,
    )
    db.add(order)
    db.flush()
    db.add(
        OrderItem(
            order_id=order.id,
            product_id=uuid.UUID(product_id),
            variant_id=uuid.UUID(v1["id"]),
            quantity=1,
            unit_price_cents=5990,
            product_name_snapshot=PRODUCT_PAYLOAD["name"],
            sku_snapshot=v1["sku"],
            variant_attributes_snapshot=v1["attributes"],
            print_mode_snapshot=PrintMode(PRODUCT_PAYLOAD["print_mode"]),
        )
    )
    db.commit()

    del_v1 = client.delete(f"/api/v1/admin/variants/{v1['id']}")
    assert del_v1.status_code == 204
    db.expire_all()
    v1_row = db.get(ProductVariantModel, uuid.UUID(v1["id"]))
    assert v1_row is not None
    assert v1_row.active is False

    # Deactivate product (soft delete) -> hidden from public catalog
    del_prod = client.delete(f"/api/v1/admin/products/{product_id}")
    assert del_prod.status_code == 204

    assert client.get("/api/v1/products").json() == []
    assert client.get(f"/api/v1/products/{PRODUCT_PAYLOAD['slug']}").status_code == 404
    assert client.get("/api/v1/products/slug-inexistente").status_code == 404


# --- Regressão: PATCH com null em coluna NOT NULL deve dar 422, nunca 500 ---

import pytest  # noqa: E402

from app.models.product import Product as ProductModel  # noqa: E402
from app.models.product import ProductVariant as ProductVariantModel  # noqa: E402
from app.schemas.product import ProductUpdate, ProductVariantUpdate  # noqa: E402

PRODUCT_NON_NULLABLE_FIELDS = [
    "slug", "name", "product_type", "print_mode",
    "description", "production_days", "active",
]
VARIANT_NON_NULLABLE_FIELDS = [
    "sku", "attributes", "price_cents", "weight_grams",
    "height_cm", "width_cm", "length_cm",
]


def _create_product_with_variant(client: TestClient, db: Session) -> tuple[dict, dict]:
    _login_as_admin(client, db)
    product = client.post("/api/v1/admin/products", json=PRODUCT_PAYLOAD).json()
    variant = client.post(
        f"/api/v1/admin/products/{product['id']}/variants",
        json=VARIANT_ZERO_STOCK_PAYLOAD,
    ).json()
    return product, variant


@pytest.mark.parametrize("field", PRODUCT_NON_NULLABLE_FIELDS)
def test_patch_product_rejects_null_for_non_nullable_field(
    client: TestClient, db: Session, field: str
) -> None:
    product, _ = _create_product_with_variant(client, db)

    resp = client.patch(f"/api/v1/admin/products/{product['id']}", json={field: None})
    assert resp.status_code == 422, resp.text
    assert field in resp.text

    # Nada foi alterado.
    unchanged = client.get(f"/api/v1/products/{product['slug']}").json()
    assert unchanged[field] == product[field]


@pytest.mark.parametrize("field", VARIANT_NON_NULLABLE_FIELDS)
def test_patch_variant_rejects_null_for_non_nullable_field(
    client: TestClient, db: Session, field: str
) -> None:
    product, variant = _create_product_with_variant(client, db)

    resp = client.patch(f"/api/v1/admin/variants/{variant['id']}", json={field: None})
    assert resp.status_code == 422, resp.text
    assert field in resp.text

    unchanged = client.get(f"/api/v1/products/{product['slug']}").json()["variants"][0]
    assert unchanged[field] == variant[field]


def test_patch_null_mixed_with_valid_field_is_atomic(client: TestClient, db: Session) -> None:
    product, variant = _create_product_with_variant(client, db)

    resp = client.patch(
        f"/api/v1/admin/variants/{variant['id']}",
        json={"price_cents": None, "weight_grams": 999},
    )
    assert resp.status_code == 422

    unchanged = client.get(f"/api/v1/products/{product['slug']}").json()["variants"][0]
    assert unchanged["weight_grams"] == variant["weight_grams"]


def test_patch_allows_null_only_on_nullable_columns(client: TestClient, db: Session) -> None:
    product, variant = _create_product_with_variant(client, db)

    # stock_qty: 0 (esgotado) -> NULL (sob encomenda)
    v = client.patch(f"/api/v1/admin/variants/{variant['id']}", json={"stock_qty": None})
    assert v.status_code == 200
    assert v.json()["stock_qty"] is None

    p = client.patch(
        f"/api/v1/admin/products/{product['id']}", json={"customization_schema": None}
    )
    assert p.status_code == 200
    assert p.json()["customization_schema"] is None

    # Payload vazio continua sendo um no-op válido.
    assert client.patch(f"/api/v1/admin/variants/{variant['id']}", json={}).status_code == 200


@pytest.mark.parametrize(
    ("schema", "model"),
    [(ProductUpdate, ProductModel), (ProductVariantUpdate, ProductVariantModel)],
)
def test_update_schema_nullability_matches_database(schema: type, model: type) -> None:
    """Se uma coluna mudar de nulabilidade (ou surgir uma nova), este teste falha."""
    columns = model.__table__.columns
    for field in schema.model_fields:
        assert field in columns, f"{schema.__name__}.{field} não existe em {model.__tablename__}"
        db_nullable = columns[field].nullable
        schema_nullable = field in schema.NULLABLE_FIELDS
        assert schema_nullable == db_nullable, (
            f"{schema.__name__}.{field}: schema aceita null={schema_nullable}, "
            f"coluna nullable={db_nullable}"
        )
