from fastapi.testclient import TestClient
from sqlalchemy import inspect

from app.db.session import engine
from app.main import app

EXPECTED_TABLES = {
    "users",
    "addresses",
    "products",
    "product_variants",
    "orders",
    "order_items",
    "shipments_and_invoices",
}


def test_health_endpoint() -> None:
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok", "storage": "local"}


def test_cors_allows_local_frontend_and_rejects_unknown_origin() -> None:
    client = TestClient(app)
    headers = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"}
    allowed = client.options("/api/v1/auth/register", headers={**headers, "Origin": "http://localhost:3000"})
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert allowed.headers["access-control-allow-credentials"] == "true"
    denied = client.options("/api/v1/auth/register", headers={**headers, "Origin": "https://unknown.example"})
    assert "access-control-allow-origin" not in denied.headers


def test_all_seven_tables_exist() -> None:
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    assert EXPECTED_TABLES.issubset(existing_tables)


def test_key_columns_and_types() -> None:
    inspector = inspect(engine)

    # product_variants: stock_qty nullable (sob encomenda) e valores monetários em INTEGER
    pv_columns = {col["name"]: col for col in inspector.get_columns("product_variants")}
    assert pv_columns["stock_qty"]["nullable"] is True
    assert "INTEGER" in str(pv_columns["price_cents"]["type"]).upper()
    assert "JSONB" in str(pv_columns["attributes"]["type"]).upper()
    assert "UUID" in str(pv_columns["id"]["type"]).upper()

    # orders: valores monetários em INTEGER e snapshot JSONB
    order_columns = {col["name"]: col for col in inspector.get_columns("orders")}
    for money_col in ("subtotal_cents", "shipping_cents", "total_cents"):
        assert "INTEGER" in str(order_columns[money_col]["type"]).upper()
    assert "JSONB" in str(order_columns["shipping_address_snapshot"]["type"]).upper()

    # order_items: unit_price_cents INTEGER, customization_data JSONB, custom_file_key VARCHAR
    item_columns = {col["name"]: col for col in inspector.get_columns("order_items")}
    assert "INTEGER" in str(item_columns["unit_price_cents"]["type"]).upper()
    assert "JSONB" in str(item_columns["customization_data"]["type"]).upper()
    assert "custom_file_url" not in item_columns
    assert item_columns["custom_file_key"]["nullable"] is True
    assert "VARCHAR" in str(item_columns["custom_file_key"]["type"]).upper()

    # order_items: snapshots imutáveis do catálogo (NOT NULL)
    assert "UUID" in str(item_columns["product_id"]["type"]).upper()
    assert item_columns["product_id"]["nullable"] is False
    assert item_columns["product_name_snapshot"]["nullable"] is False
    assert item_columns["sku_snapshot"]["nullable"] is False
    assert item_columns["print_mode_snapshot"]["nullable"] is False
    assert item_columns["variant_attributes_snapshot"]["nullable"] is False
    assert "JSONB" in str(item_columns["variant_attributes_snapshot"]["type"]).upper()

    item_fks = inspector.get_foreign_keys("order_items")
    product_fk = next(fk for fk in item_fks if fk["constrained_columns"] == ["product_id"])
    assert product_fk["referred_table"] == "products"
    assert product_fk["options"].get("ondelete") == "RESTRICT"

    # CHECK constraints de dinheiro/quantidade/estoque
    def _checks(table: str) -> set[str]:
        return {c["name"] for c in inspector.get_check_constraints(table)}

    assert {
        "ck_order_items_quantity_positive",
        "ck_order_items_unit_price_cents_non_negative",
    }.issubset(_checks("order_items"))
    assert {
        "ck_orders_subtotal_cents_non_negative",
        "ck_orders_shipping_cents_non_negative",
        "ck_orders_total_cents_non_negative",
    }.issubset(_checks("orders"))
    assert "ck_product_variants_stock_qty_non_negative" in _checks("product_variants")

    # shipments_and_invoices: 1:1 com orders (unique constraint em order_id)
    si_uniques = inspector.get_unique_constraints("shipments_and_invoices")
    assert any(u["column_names"] == ["order_id"] for u in si_uniques)

    # PostgreSQL enums criados
    enum_names = {e["name"] for e in inspector.get_enums()}
    expected_enums = {
        "user_role",
        "product_type",
        "print_mode",
        "payment_status",
        "fulfillment_status",
        "nfe_status",
        "label_status",
    }
    assert expected_enums.issubset(enum_names)
