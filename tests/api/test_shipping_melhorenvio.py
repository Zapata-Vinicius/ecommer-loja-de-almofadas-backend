"""Testes HTTP da Etapa 10: Melhor Envio, validação de medidas e pedidos."""

from typing import Any
from datetime import UTC, datetime
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.api.routes.shipping import QuoteLimiter, quote_limiter
from app.db.session import SessionLocal, get_db
from app.main import app
from app.models.address import Address
from app.models.order import Order
from app.models.product import PrintMode, Product, ProductType, ProductVariant
from app.models.user import User, UserRole
from app.services.shipping import (
    MelhorEnvioShippingProvider,
    clear_quote_cache,
    get_shipping_provider_dep,
)
from app.services.shipping.melhorenvio import _BoundedTTLCache
from app.services.storage_service import get_storage_adapter_dep


class _StubHttpxClient:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def __enter__(self) -> "_StubHttpxClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def post(
        self, url: str, *, json: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        return self._handler(url, json, headers)


def _create_user_and_login(
    client: TestClient, db: Session, *, role: UserRole = UserRole.CUSTOMER
) -> User:
    email = f"me-test-{uuid.uuid4().hex[:8]}@example.com"
    cpf = f"{uuid.uuid4().int % 10**11:011d}"
    user = User(
        name="Cliente Teste",
        email=email,
        cpf_cnpj=cpf,
        phone="11999990000",
        password_hash=hash_password("SenhaForte123!"),
        role=role,
        email_verified_at=datetime.now(UTC),
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "SenhaForte123!"},
    )
    assert resp.status_code == 200, resp.text
    return user


def _create_address(db: Session, user: User) -> Address:
    address = Address(
        user_id=user.id,
        zip_code="20040-002",
        street="Rua da Assembleia",
        number="10",
        complement="Sala 101",
        neighborhood="Centro",
        city="Rio de Janeiro",
        state="RJ",
        is_default=True,
    )
    db.add(address)
    db.commit()
    db.refresh(address)
    return address


def _create_variant(db: Session) -> tuple[Product, ProductVariant]:
    product = Product(
        slug=f"almofada-me-{uuid.uuid4().hex[:8]}",
        name="Almofada Melhor Envio",
        product_type=ProductType.ALMOFADA,
        print_mode=PrintMode.READY_MADE,
        description="Almofada para teste de frete real.",
        production_days=2,
        active=True,
    )
    db.add(product)
    db.flush()

    variant = ProductVariant(
        product_id=product.id,
        sku=f"SKU-ME-{uuid.uuid4().hex[:8]}",
        attributes={"size": "45x45"},
        price_cents=7990,
        stock_qty=10,
        weight_grams=500,
        height_cm=14,
        width_cm=45,
        length_cm=45,
    )
    db.add(variant)
    db.commit()
    db.refresh(product)
    db.refresh(variant)
    return product, variant


def test_melhorenvio_quote_and_order_flow_end_to_end(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_quote_cache()
    calls = 0

    def handler(
        url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json=[
                {
                    "id": 2,
                    "name": "SEDEX",
                    "price": "42.50",
                    "delivery_time": 2,
                    "company": {"name": "Correios"},
                },
                {
                    "id": 1,
                    "name": "PAC",
                    "price": "24.90",
                    "delivery_time": 6,
                    "company": {"name": "Correios"},
                },
                {
                    "id": 9,
                    "name": "Indisponivel",
                    "error": "Peso excedido",
                    "price": "10.00",
                    "delivery_time": 3,
                    "company": {"name": "Jadlog"},
                },
            ],
        )

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubHttpxClient(handler))
    shared_cache = _BoundedTTLCache(max_size=16)
    provider = MelhorEnvioShippingProvider(
        env="sandbox",
        token="sandbox-token-value",
        origin_cep="01001000",
        user_agent="LojaAlmofadas (contato@exemplo.com.br)",
        cache=shared_cache,
    )
    app.dependency_overrides[get_shipping_provider_dep] = lambda: provider
    try:
        product, variant = _create_variant(db)

        # 1) Cotação retorna opções padronizadas ordenadas por preço.
        quote_resp = client.post(
            "/api/v1/shipping/quote",
            json={
                "dest_zip_code": "20040-002",
                "items": [{"variant_id": str(variant.id), "quantity": 2}],
            },
        )
        assert quote_resp.status_code == 200, quote_resp.text
        quote_body = quote_resp.json()
        assert quote_body["dest_zip_code"] == "20040002"
        assert len(quote_body["options"]) == 2
        assert quote_body["options"][0] == {
            "service_id": "1",
            "service_code": "1",
            "carrier": "Correios",
            "service_name": "PAC",
            "price_cents": 2490,
            "delivery_days": 6,
            "estimated_days": 6,
            "provider": "melhorenvio",
        }
        assert quote_body["options"][1]["service_id"] == "2"
        assert quote_body["options"][1]["price_cents"] == 4250

        # 2) Login como cliente e tenta manipular shipping_cents no payload (deve falhar com 422).
        customer = _create_user_and_login(client, db, role=UserRole.CUSTOMER)
        address = _create_address(db, customer)

        tampered = client.post(
            "/api/v1/orders",
            json={
                "address_id": str(address.id),
                "shipping_service_id": "1",
                "shipping_cents": 0,
                "items": [
                    {
                        "product_id": str(product.id),
                        "variant_id": str(variant.id),
                        "quantity": 2,
                    }
                ],
            },
        )
        assert tampered.status_code == 422

        # 3) Serviço inexistente retorna 422 invalid_shipping_service.
        invalid_svc = client.post(
            "/api/v1/orders",
            json={
                "address_id": str(address.id),
                "shipping_service_id": "999",
                "items": [
                    {
                        "product_id": str(product.id),
                        "variant_id": str(variant.id),
                        "quantity": 2,
                    }
                ],
            },
        )
        assert invalid_svc.status_code == 422
        assert invalid_svc.json()["detail"]["code"] == "invalid_shipping_service"

        # 4) Criação legítima reaproveita cache da cotação e persiste metadados.
        order_resp = client.post(
            "/api/v1/orders",
            json={
                "address_id": str(address.id),
                "shipping_service_id": "2",
                "items": [
                    {
                        "product_id": str(product.id),
                        "variant_id": str(variant.id),
                        "quantity": 2,
                    }
                ],
            },
        )
        assert order_resp.status_code == 201, order_resp.text
        order_body = order_resp.json()
        assert calls == 1  # cotação + tentativas + pedido reutilizaram o cache
        assert order_body["subtotal_cents"] == 15980
        assert order_body["shipping_cents"] == 4250
        assert order_body["total_cents"] == 20230
        assert order_body["shipping_provider"] == "melhorenvio"
        assert order_body["shipping_service_id"] == "2"
        assert order_body["shipping_service_name"] == "SEDEX"
        assert order_body["shipping_carrier"] == "Correios"
        assert order_body["shipping_estimated_days"] == 2

        # 5) Admin também enxerga carrier, service_name e estimated_days.
        _create_user_and_login(client, db, role=UserRole.ADMIN)
        admin_resp = client.get(f"/api/v1/admin/orders/{order_body['id']}")
        assert admin_resp.status_code == 200, admin_resp.text
        admin_body = admin_resp.json()
        assert admin_body["shipping_provider"] == "melhorenvio"
        assert admin_body["shipping_service_id"] == "2"
        assert admin_body["shipping_carrier"] == "Correios"
        assert admin_body["shipping_service_name"] == "SEDEX"
        assert admin_body["shipping_estimated_days"] == 2
    finally:
        app.dependency_overrides.pop(get_shipping_provider_dep, None)


def test_melhorenvio_provider_503_maps_to_shipping_provider_unavailable(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_handler(
        url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubHttpxClient(failing_handler))
    provider = MelhorEnvioShippingProvider(
        env="sandbox",
        token="sandbox-token-value",
        origin_cep="01001000",
        user_agent="LojaAlmofadas (contato@exemplo.com.br)",
        cache=_BoundedTTLCache(max_size=8),
    )
    app.dependency_overrides[get_shipping_provider_dep] = lambda: provider
    try:
        _, variant = _create_variant(db)
        resp = client.post(
            "/api/v1/shipping/quote",
            json={
                "dest_zip_code": "20040002",
                "items": [{"variant_id": str(variant.id), "quantity": 1}],
            },
        )
        assert resp.status_code == 503
        assert resp.json()["detail"]["code"] == "shipping_provider_unavailable"
    finally:
        app.dependency_overrides.pop(get_shipping_provider_dep, None)


@pytest.mark.parametrize(
    "bad_dimensions",
    [
        {"weight_grams": 0, "height_cm": 10, "width_cm": 45, "length_cm": 45},
        {"weight_grams": -10, "height_cm": 10, "width_cm": 45, "length_cm": 45},
        {"weight_grams": 100_001, "height_cm": 10, "width_cm": 45, "length_cm": 45},
        {"weight_grams": 400, "height_cm": 0, "width_cm": 45, "length_cm": 45},
        {"weight_grams": 400, "height_cm": 301, "width_cm": 45, "length_cm": 45},
        {"weight_grams": 400, "height_cm": 10, "width_cm": 301, "length_cm": 45},
        {"weight_grams": 400, "height_cm": 10, "width_cm": 45, "length_cm": 301},
    ],
)
def test_admin_variant_rejects_invalid_or_out_of_bounds_dimensions(
    client: TestClient, db: Session, bad_dimensions: dict[str, int]
) -> None:
    _create_user_and_login(client, db, role=UserRole.ADMIN)
    product, variant = _create_variant(db)

    create_resp = client.post(
        f"/api/v1/admin/products/{product.id}/variants",
        json={
            "sku": f"SKU-BAD-{uuid.uuid4().hex[:6]}",
            "attributes": {"size": "45x45"},
            "price_cents": 5000,
            **bad_dimensions,
        },
    )
    assert create_resp.status_code == 422

    patch_resp = client.patch(
        f"/api/v1/admin/products/{product.id}/variants/{variant.id}",
        json=bad_dimensions,
    )
    assert patch_resp.status_code == 422


def test_quote_limits_and_releases_database(client, db, monkeypatch):
    _, variant = _create_variant(db)
    line = {"variant_id": str(variant.id), "quantity": 50}
    url = "/api/v1/shipping/quote"
    body = {"dest_zip_code": "20040002", "items": [line, line]}
    limiter = QuoteLimiter(limit=3)
    overrides = app.dependency_overrides
    monkeypatch.setitem(overrides, quote_limiter.check, limiter.check)
    with SessionLocal() as session:
        monkeypatch.setitem(overrides, get_db, lambda: session)

        calls = []

        def handler(url, payload, headers):
            assert not session.in_transaction()
            assert len(payload["products"]) == 1
            assert payload["products"][0]["quantity"] == 100
            calls.append(payload)
            return httpx.Response(429) if len(calls) == 1 else httpx.Response(200, json=[])

        monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubHttpxClient(handler))
        monkeypatch.setitem(overrides, get_shipping_provider_dep, _test_provider)
        invalid = {**body, "items": [line, {**line, "quantity": 51}]}
        assert client.post(url, json=invalid).status_code == 422
        assert client.post(url, json=body).status_code == 429
        assert client.post(url, json=body).status_code == 200
        response = client.post(url, json=body)
        assert response.status_code == 429
        assert response.json()["detail"]["code"] == "shipping_rate_limited"
        assert len(calls) == 2


def _test_provider():
    return MelhorEnvioShippingProvider(
        env="sandbox", token="fake", origin_cep="01001000", user_agent="Test",
        cache=_BoundedTTLCache(),
    )


@pytest.mark.parametrize("change_twice", [False, True])
def test_order_requotes_outside_transaction_with_custom_variants(
    client, db, monkeypatch, change_twice
):
    user = _create_user_and_login(client, db)
    address = _create_address(db, user)
    product, variant = _create_variant(db)
    product.print_mode = PrintMode.CUSTOM
    db.commit()
    lines = [
        {"product_id": str(product.id), "variant_id": str(variant.id), "quantity": qty,
         "custom_file_key": f"uploads/prints/{user.id}/{uuid.uuid4()}.png"}
        for qty in (1, 2)
    ]
    body = {"address_id": str(address.id), "items": lines, "shipping_service_id": "1"}
    calls = []
    overrides = app.dependency_overrides
    monkeypatch.setitem(overrides, get_shipping_provider_dep, _test_provider)

    class FakeStorage:
        def exists(self, key):
            return True

    monkeypatch.setitem(overrides, get_storage_adapter_dep, FakeStorage)
    with SessionLocal() as session:
        monkeypatch.setitem(overrides, get_db, lambda: session)

        def handler(url, payload, headers):
            assert not session.in_transaction()
            item, = payload["products"]
            assert item["quantity"] == 3
            calls.append((item["weight"], item["width"], item["insurance_value"]))
            if len(calls) == 1 or change_twice:
                variant.weight_grams += 100
                variant.width_cm += 1
                variant.price_cents += 100
                db.commit()
            return httpx.Response(200, json=[{
                "id": "1", "name": "PAC", "delivery_time": 4, "price": 10 * len(calls),
            }])

        monkeypatch.setattr(httpx, "Client", lambda **kwargs: _StubHttpxClient(handler))
        url = "/api/v1/orders"
        assert client.post(url, json={**body, "shipping_service_code": "2"}).status_code == 422
        response = client.post(url, json=body)
        assert calls == [(0.5, 45, 79.9), (0.6, 46, 80.9)]
        if change_twice:
            assert response.status_code == 409
            assert response.json()["detail"]["code"] == "shipping_quote_changed"
            assert db.query(Order).count() == 0
            assert not session.in_transaction()
        else:
            assert response.status_code == 201, response.text
            order = response.json()
            assert order["shipping_cents"] == 2000
            assert order["total_cents"] == 8090 * 3 + 2000
            assert [i["custom_file_key"] for i in order["items"]] == [
                i["custom_file_key"] for i in lines
            ]
