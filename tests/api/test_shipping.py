"""Testes HTTP de cotação de frete (Etapa 4A)."""

import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from app.models.product import PrintMode, Product, ProductType, ProductVariant


def _make_variant(db: Session, *, active: bool = True) -> ProductVariant:
    product = Product(
        slug=f"almofada-frete-{uuid.uuid4().hex[:8]}",
        name="Almofada Frete",
        product_type=ProductType.ALMOFADA,
        print_mode=PrintMode.READY_MADE,
        description="Almofada para cotação de frete.",
        production_days=1,
        active=active,
    )
    db.add(product)
    db.flush()

    variant = ProductVariant(
        product_id=product.id,
        sku=f"SKU-FRT-{uuid.uuid4().hex[:8]}",
        attributes={"size": "45x45"},
        price_cents=5990,
        stock_qty=10,
        weight_grams=400,
        height_cm=12,
        width_cm=45,
        length_cm=45,
    )
    db.add(variant)
    db.commit()
    db.refresh(variant)
    return variant


@pytest.mark.parametrize("zip_code", ["01001-000", "01001000"])
def test_quote_shipping_returns_mock_options(
    client: TestClient, db: Session, zip_code: str
) -> None:
    variant = _make_variant(db)
    resp = client.post(
        "/api/v1/shipping/quote",
        json={
            "dest_zip_code": zip_code,
            "items": [{"variant_id": str(variant.id), "quantity": 2}],
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["dest_zip_code"] == "01001000"
    assert len(body["options"]) == 2
    codes = {opt["service_code"]: opt for opt in body["options"]}
    assert codes["mock_pac"]["price_cents"] == 1990
    assert codes["mock_pac"]["estimated_days"] == 7
    assert codes["mock_sedex"]["price_cents"] == 3490
    assert codes["mock_sedex"]["estimated_days"] == 2


@pytest.mark.parametrize("bad_zip", ["", "1234", "01001-00", "abcde-123", "010010000"])
def test_quote_shipping_invalid_zip_returns_422(
    client: TestClient, db: Session, bad_zip: str
) -> None:
    variant = _make_variant(db)
    resp = client.post(
        "/api/v1/shipping/quote",
        json={
            "dest_zip_code": bad_zip,
            "items": [{"variant_id": str(variant.id), "quantity": 1}],
        },
    )
    assert resp.status_code == 422


def test_quote_shipping_empty_items_returns_422(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/shipping/quote",
        json={"dest_zip_code": "01001-000", "items": []},
    )
    assert resp.status_code == 422


def test_quote_shipping_unknown_variant_returns_422(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/shipping/quote",
        json={
            "dest_zip_code": "01001-000",
            "items": [{"variant_id": str(uuid.uuid4()), "quantity": 1}],
        },
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "product_unavailable"


def test_quote_shipping_inactive_product_returns_422(
    client: TestClient, db: Session
) -> None:
    variant = _make_variant(db, active=False)
    resp = client.post(
        "/api/v1/shipping/quote",
        json={
            "dest_zip_code": "01001-000",
            "items": [{"variant_id": str(variant.id), "quantity": 1}],
        },
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "product_unavailable"
