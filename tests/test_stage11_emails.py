"""Testes completos da Etapa 11: verificação de e-mail e e-mails transacionais de pedido."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import re
import secrets
from typing import Any
from urllib.parse import parse_qs, urlsplit
import uuid

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr, ValidationError
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.db.session import SessionLocal, engine, get_db
from app.main import app
from app.models.email import EmailDelivery, EmailDeliveryStatus, EmailVerificationToken
from app.models.order import Order
from app.models.user import User
from app.services import email_service
from app.services.email import (
    ResendEmailProvider,
    get_email_provider_dep,
)
from app.services.email.base import sanitize_error_message
from app.services.email.templates import (
    OrderEmailSnapshot,
    OrderItemEmailSnapshot,
    format_brl,
    format_datetime_br,
    render_account_verification_email,
    render_order_paid_email,
    render_order_refunded_email,
    render_order_shipped_email,
)
from tests.database_guard import require_test_database
from tests.api.test_mercadopago import (  # noqa: F401
    MercadoPagoAPI,
    PREFERENCE_ROUTE,
    SECRET as MP_SECRET,
    WEBHOOK_ROUTE,
    mp,
)
from tests.api.test_orders import (  # noqa: F401
    Customer,
    admin_client,
    customer,
    item,
    make_address,
    make_customer,
    make_variant,
    post_order,
    storage,
)

STRONG_SECRET = secrets.token_urlsafe(64)


def _sign_mp_webhook(data_id: str, secret: str = MP_SECRET) -> dict[str, str]:
    request_id = f"req-{uuid.uuid4().hex[:12]}"
    ts = "1700000000"
    manifest = f"id:{data_id};request-id:{request_id};ts:{ts};"
    digest = hmac.new(secret.encode("utf-8"), manifest.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "x-request-id": request_id,
        "x-signature": f"ts={ts},v1={digest}",
    }


def _extract_token_from_url(url: str) -> str:
    qs = parse_qs(urlsplit(url).query)
    return qs["token"][0]


@pytest.fixture(autouse=True)
def no_transaction_during_resend(monkeypatch):
    # Cada request enxerga apenas suas sessões, inclusive nos testes concorrentes.
    sessions = ContextVar("email_sessions", default=None)
    observed = []

    def session_factory():
        session = SessionLocal()
        if (current := sessions.get()) is not None:
            current.append(session)
        return session

    async def request_db():
        token = sessions.set([])
        try:
            with session_factory() as session:
                yield session
        finally:
            sessions.reset(token)

    original_post = httpx.Client.post

    def checked_post(client, url, *args, **kwargs):
        if str(url) == "https://api.resend.com/emails":
            observed.append(any(session.in_transaction() for session in sessions.get() or []))
        return original_post(client, url, *args, **kwargs)

    monkeypatch.setitem(app.dependency_overrides, get_db, request_db)
    monkeypatch.setattr(email_service, "SessionLocal", session_factory)
    monkeypatch.setattr(httpx.Client, "post", checked_post)
    yield
    assert not any(observed), "Uma sessão manteve transação aberta durante o envio"


def _make_resend_provider(
    handler: Any,
    *,
    api_key: str = "re_test_secret_1234567890",
    email_from: str = "Encantos do Lar <no-reply@encantosdolar.com.br>",
) -> ResendEmailProvider:
    transport = httpx.MockTransport(handler)
    return ResendEmailProvider(
        api_key=api_key,
        email_from=email_from,
        client_factory=lambda: httpx.Client(transport=transport, timeout=8.0),
    )


# --------------------------------------------------------------------------- #
# 1. Config & SecretStr hiding
# --------------------------------------------------------------------------- #


def test_resend_config_requires_api_key_and_email_from_and_hides_secret() -> None:
    leaked_key = "re_live_super_secret_value_999"

    with pytest.raises(ValidationError, match="RESEND_API_KEY"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env="development",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=False,
            email_provider="resend",
            email_from="Loja <no-reply@example.com>",
        )

    with pytest.raises(ValidationError, match="EMAIL_FROM") as exc_info:
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env="development",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=False,
            email_provider="resend",
            resend_api_key=leaked_key,
        )

    assert leaked_key not in repr(exc_info.value.errors())
    assert leaked_key not in exc_info.value.json()
    assert leaked_key not in str(exc_info.value)

    valid = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="development",
        jwt_secret_key=STRONG_SECRET,
        cookie_secure=False,
        email_provider="resend",
        resend_api_key=leaked_key,
        email_from="Encantos do Lar <no-reply@example.com>",
    )
    assert valid.email_provider == "resend"
    assert leaked_key not in repr(valid)
    assert leaked_key not in str(valid.model_dump())


@pytest.mark.parametrize(
    "bad_from",
    [
        "not-an-email",
        "Loja <no-reply@example.com>\r\nBcc: evil@example.com",
        "Ação <no-reply@example.com>",
        "a@example.com, b@example.com",
    ],
)
def test_email_from_rejects_invalid_or_non_ascii(bad_from: str) -> None:
    with pytest.raises(ValidationError, match="EMAIL_FROM"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env="development",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=False,
            email_from=bad_from,
        )


# --------------------------------------------------------------------------- #
# 2. Templates & HTML Escaping
# --------------------------------------------------------------------------- #


def test_templates_escape_html_and_format_brl_and_sao_paulo_time() -> None:
    assert format_brl(12990) == "R$ 129,90"
    assert format_brl(129990) == "R$ 1.299,90"

    utc_dt = datetime(2026, 12, 18, 18, 30, tzinfo=UTC)
    assert format_datetime_br(utc_dt) == "18/12/2026 às 15:30"

    ver = render_account_verification_email(
        user_name='<script>alert("xss")</script>',
        verification_url='https://loja.example.com/verify-email?token=abc&x="1"',
        expire_hours=24,
    )
    assert "<script>" not in ver.html
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in ver.html

    order_snap = OrderEmailSnapshot(
        order_id="12345678-1234-4234-8234-1234567890ab",
        short_code="12345678",
        customer_name='<img src=x onerror="alert(1)">',
        customer_email="cliente@example.com",
        subtotal_cents=10000,
        shipping_cents=2550,
        total_cents=12550,
        created_at=utc_dt,
        paid_at=utc_dt,
        shipping_carrier='<b>Carrier</b>',
        shipping_service_name="SEDEX",
        items=(
            OrderItemEmailSnapshot(
                product_name='Almofada <svg onload=alert(1)>',
                sku='SKU-"1"',
                quantity=2,
                unit_price_cents=5000,
            ),
        ),
    )

    paid = render_order_paid_email(order=order_snap, order_url="https://loja.example.com/pedidos/1")
    assert "<img " not in paid.html
    assert "<svg " not in paid.html
    assert "R$ 125,50" in paid.html
    assert "18/12/2026 às 15:30" in paid.html

    shipped = render_order_shipped_email(
        order=order_snap,
        tracking_code='BR<script>1</script>',
        tracking_carrier='Transp "<i>X</i>"',
        order_url="https://loja.example.com/pedidos/1",
    )
    assert "<script>" not in shipped.html
    assert "<i>X</i>" not in shipped.html
    assert "BR&lt;script&gt;1&lt;/script&gt;" in shipped.html
    assert "Transp &quot;&lt;i&gt;X&lt;/i&gt;&quot;" in shipped.html

    refunded = render_order_refunded_email(
        order=order_snap,
        order_url="https://loja.example.com/pedidos/1",
        refunded_at=utc_dt,
    )
    assert "<img " not in refunded.html
    assert "R$ 125,50" in refunded.html


# --------------------------------------------------------------------------- #
# 3. Account verification, resend rate-limit, and order creation gate
# --------------------------------------------------------------------------- #


def test_register_verify_expired_reused_resend_and_order_gate(
    client: TestClient,
    db: Session,
) -> None:
    sent_requests: list[httpx.Request] = []
    sent_payloads: list[dict[str, Any]] = []

    def resend_ok(request: httpx.Request) -> httpx.Response:
        sent_requests.append(request)
        sent_payloads.append(httpx.Response(200, content=request.content).json())
        return httpx.Response(200, json={"id": f"re_msg_{len(sent_requests)}"})

    provider = _make_resend_provider(resend_ok)
    app.dependency_overrides[get_email_provider_dep] = lambda: provider
    try:
        reg_resp = client.post(
            "/api/v1/auth/register",
            json={
                "name": "Ana Verificação",
                "email": "ana.verify@example.com",
                "password": "StrongPassword123!",
                "cpf_cnpj": "12345678909",
                "phone": "11999990001",
            },
        )
        assert reg_resp.status_code == 201, reg_resp.text
        reg_data = reg_resp.json()
        assert reg_data["email_verified"] is False
        assert reg_data["email_verified_at"] is None
        user_id = uuid.UUID(reg_data["id"])

        # Token armazenado apenas como SHA-256 e entrega SENT no Resend
        assert len(sent_requests) == 1
        assert sent_requests[0].headers["Authorization"] == "Bearer re_test_secret_1234567890"
        assert sent_requests[0].headers["Idempotency-Key"].startswith("email_verification:")
        match = re.search(r"https?://[^\s\"'<>]+/verify-email\?token=[^\s\"'<>]+", sent_payloads[0]["text"])
        assert match is not None
        first_token = _extract_token_from_url(match.group(0))

        db_token = db.scalar(
            select(EmailVerificationToken).where(EmailVerificationToken.user_id == user_id)
        )
        assert db_token is not None
        assert db_token.token_hash == hashlib.sha256(first_token.encode("utf-8")).hexdigest()
        assert db_token.token_hash != first_token

        delivery = db.scalar(select(EmailDelivery).where(EmailDelivery.user_id == user_id))
        assert delivery is not None
        assert delivery.status == EmailDeliveryStatus.SENT
        assert delivery.provider == "resend"
        assert delivery.provider_message_id == "re_msg_1"
        assert delivery.attempts == 1

        # Login e /auth/me mostram email_verified=False
        login_resp = client.post(
            "/api/v1/auth/login",
            json={"email": "ana.verify@example.com", "password": "StrongPassword123!"},
        )
        assert login_resp.status_code == 200
        assert login_resp.json()["email_verified"] is False
        assert login_resp.json()["email_verified_at"] is None

        me_resp = client.get("/api/v1/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.json()["email_verified"] is False

        # Criar pedido antes de verificar e-mail -> 403 email_not_verified
        address = make_address(db, user_id)
        variant = make_variant(db, price_cents=5000, stock_qty=10)
        blocked_order = client.post(
            "/api/v1/orders",
            json={
                "address_id": str(address.id),
                "shipping_service_code": "mock_pac",
                "items": [item(variant)],
            },
        )
        assert blocked_order.status_code == 403
        assert blocked_order.json()["detail"]["code"] == "email_not_verified"

        # Reenvio invalida o token anterior e envia um novo
        resend_1 = client.post("/api/v1/auth/resend-verification")
        assert resend_1.status_code == 200
        assert resend_1.json()["sent"] is True

        # Token antigo agora é inválido (422)
        old_token_resp = client.post("/api/v1/auth/verify-email", json={"token": first_token})
        assert old_token_resp.status_code == 422
        assert old_token_resp.json()["detail"]["code"] == "invalid_or_expired_verification_token"

        # Rate limit no reenvio (3 permitidos por usuário, 4º retorna 429)
        assert client.post("/api/v1/auth/resend-verification").status_code == 200
        assert client.post("/api/v1/auth/resend-verification").status_code == 200
        rate_limited = client.post("/api/v1/auth/resend-verification")
        assert rate_limited.status_code == 429
        assert rate_limited.json()["detail"]["code"] == "verification_email_rate_limited"
        assert "Retry-After" in rate_limited.headers

        # Pega o token mais recente enviado
        latest_match = re.search(
            r"https?://[^\s\"'<>]+/verify-email\?token=[^\s\"'<>]+",
            sent_payloads[-1]["text"],
        )
        assert latest_match is not None
        latest_token = _extract_token_from_url(latest_match.group(0))

        # Testar expiração: cria um token expirado manualmente e valida 422
        expired_raw = secrets.token_urlsafe(32)
        db.add(
            EmailVerificationToken(
                user_id=user_id,
                token_hash=email_service.hash_verification_token(expired_raw),
                expires_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        db.commit()
        expired_resp = client.post("/api/v1/auth/verify-email", json={"token": expired_raw})
        assert expired_resp.status_code == 422
        assert expired_resp.json()["detail"]["code"] == "invalid_or_expired_verification_token"

        # Confirmar e-mail com token válido
        verify_resp = client.post("/api/v1/auth/verify-email", json={"token": latest_token})
        assert verify_resp.status_code == 200, verify_resp.text
        assert verify_resp.json()["verified"] is True
        assert verify_resp.json()["email_verified_at"] is not None

        # Reutilizar o mesmo token -> 422
        reuse_resp = client.post("/api/v1/auth/verify-email", json={"token": latest_token})
        assert reuse_resp.status_code == 422
        assert reuse_resp.json()["detail"]["code"] == "invalid_or_expired_verification_token"

        # /auth/me agora retorna email_verified=True
        me_verified = client.get("/api/v1/auth/me")
        assert me_verified.status_code == 200
        assert me_verified.json()["email_verified"] is True
        assert me_verified.json()["email_verified_at"] is not None

        # Agora POST /api/v1/orders é liberado!
        allowed_order = client.post(
            "/api/v1/orders",
            json={
                "address_id": str(address.id),
                "shipping_service_code": "mock_pac",
                "items": [item(variant)],
            },
        )
        assert allowed_order.status_code == 201, allowed_order.text
    finally:
        app.dependency_overrides.pop(get_email_provider_dep, None)


def test_register_succeeds_even_when_resend_fails(client: TestClient, db: Session) -> None:
    def resend_down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "Internal Resend failure"})

    provider = _make_resend_provider(resend_down)
    app.dependency_overrides[get_email_provider_dep] = lambda: provider
    try:
        resp = client.post(
            "/api/v1/auth/register",
            json={
                "name": "Bruno Resiliente",
                "email": "bruno.fail@example.com",
                "password": "StrongPassword123!",
                "cpf_cnpj": "98765432100",
                "phone": "11999990002",
            },
        )
        assert resp.status_code == 201, resp.text
        user_id = uuid.UUID(resp.json()["id"])

        delivery = db.scalar(select(EmailDelivery).where(EmailDelivery.user_id == user_id))
        assert delivery is not None
        assert delivery.status == EmailDeliveryStatus.FAILED
        assert delivery.attempts == 1
        assert delivery.error_message is not None
        assert "500" in delivery.error_message
    finally:
        app.dependency_overrides.pop(get_email_provider_dep, None)


# --------------------------------------------------------------------------- #
# 4. Order emails: PAID, SHIPPED, REFUNDED, Idempotency, Failure Resilience & Admin Retry
# --------------------------------------------------------------------------- #


def test_order_paid_shipped_refunded_emails_idempotency_and_admin_retry(
    customer: Customer,
    admin_client: TestClient,
    db: Session,
    mp: MercadoPagoAPI,  # noqa: F811
) -> None:
    resend_calls: list[dict[str, Any]] = []
    should_fail = {"value": True}

    def resend_handler(request: httpx.Request) -> httpx.Response:
        body = httpx.Response(200, content=request.content).json()
        resend_calls.append(
            {
                "idempotency_key": request.headers.get("Idempotency-Key"),
                "to": body["to"],
                "subject": body["subject"],
                "html": body["html"],
                "text": body["text"],
            }
        )
        if should_fail["value"]:
            return httpx.Response(503, json={"message": "Resend temporarily unavailable"})
        return httpx.Response(200, json={"id": f"re_order_{len(resend_calls)}"})

    provider = _make_resend_provider(resend_handler)
    app.dependency_overrides[get_email_provider_dep] = lambda: provider
    try:
        address = make_address(db, customer.id)
        variant = make_variant(db, price_cents=8900, stock_qty=5)
        order_resp = post_order(customer, address, [item(variant)])
        assert order_resp.status_code == 201, order_resp.text
        order_data = order_resp.json()
        order_id = order_data["id"]

        pref_resp = customer.client.post(PREFERENCE_ROUTE, json={"order_id": order_id})
        assert pref_resp.status_code == 200, pref_resp.text

        # 1) Webhook PAID com Resend falhando: webhook NÃO pode quebrar!
        mp.payment("5550001", order_data, "approved")
        wh_paid = customer.client.post(
            f"{WEBHOOK_ROUTE}?type=payment&data.id=5550001",
            headers=_sign_mp_webhook("5550001"),
            json={"type": "payment", "data": {"id": "5550001"}},
        )
        assert wh_paid.status_code == 200, wh_paid.text
        assert wh_paid.json()["status"] == "processed"
        assert wh_paid.json()["payment_status"] == "PAID"

        # Webhook duplicado não cria novo envio
        wh_paid_dup = customer.client.post(
            f"{WEBHOOK_ROUTE}?type=payment&data.id=5550001",
            headers=_sign_mp_webhook("5550001"),
            json={"type": "payment", "data": {"id": "5550001"}},
        )
        assert wh_paid_dup.status_code == 200
        assert wh_paid_dup.json()["reason"] == "already_processed"
        assert len(resend_calls) == 1
        assert resend_calls[0]["idempotency_key"] == f"order_paid:{order_id}"

        # GET /admin/orders/{order_id} expõe email_deliveries com FAILED
        detail_resp = admin_client.get(f"/api/v1/admin/orders/{order_id}")
        assert detail_resp.status_code == 200, detail_resp.text
        deliveries = detail_resp.json()["email_deliveries"]
        assert len(deliveries) == 1
        paid_delivery = deliveries[0]
        assert paid_delivery["template_name"] == "order_paid"
        assert paid_delivery["status"] == "FAILED"
        assert paid_delivery["attempts"] == 1
        assert paid_delivery["can_retry"] is True
        assert "503" in (paid_delivery["error_message"] or "")

        # Cliente comum não pode chamar retry (admin-only -> 403)
        forbidden_retry = customer.client.post(
            f"/api/v1/admin/orders/{order_id}/emails/{paid_delivery['id']}/retry"
        )
        assert forbidden_retry.status_code == 403

        # Admin reenvia com Resend recuperado -> SENT
        should_fail["value"] = False
        retry_resp = admin_client.post(
            f"/api/v1/admin/orders/{order_id}/emails/{paid_delivery['id']}/retry"
        )
        assert retry_resp.status_code == 200, retry_resp.text
        retried = retry_resp.json()
        assert resend_calls[0] == resend_calls[1]
        assert retried["can_retry"] is False
        assert retried["status"] == "SENT"
        assert retried["attempts"] == 2
        assert retried["provider_message_id"] is not None
        assert retried["error_message"] is None

        # Retry em entrega já SENT -> 409
        retry_again = admin_client.post(
            f"/api/v1/admin/orders/{order_id}/emails/{paid_delivery['id']}/retry"
        )
        assert retry_again.status_code == 409
        assert retry_again.json()["detail"]["code"] == "email_delivery_not_failed"

        # 2) Expedição manual SHIPPED (mesmo se Resend falhar, expedição não quebra)
        assert (
            admin_client.patch(
                f"/api/v1/admin/orders/{order_id}/fulfillment",
                json={"fulfillment_status": "READY_TO_SHIP"},
            ).status_code
            == 200
        )

        should_fail["value"] = False
        ship_resp = admin_client.patch(
            f"/api/v1/admin/orders/{order_id}/fulfillment",
            json={
                "fulfillment_status": "SHIPPED",
                "tracking_code": "BR987654321BR",
                "tracking_carrier": "Correios SEDEX",
            },
        )
        assert ship_resp.status_code == 200, ship_resp.text
        ship_data = ship_resp.json()
        assert ship_data["fulfillment_status"] == "SHIPPED"
        shipped_deliveries = [
            d for d in ship_data["email_deliveries"] if d["template_name"] == "order_shipped"
        ]
        assert len(shipped_deliveries) == 1
        assert shipped_deliveries[0]["status"] == "SENT"
        assert shipped_deliveries[0]["idempotency_key"] == f"order_shipped:{order_id}:BR987654321BR"
        assert "BR987654321BR" in resend_calls[-1]["html"]
        assert "Correios SEDEX" in resend_calls[-1]["html"]

        # Enfileirar novamente a mesma chave order_shipped é idempotente (ignora duplicata)
        order_obj = db.get(Order, uuid.UUID(order_id))
        assert order_obj is not None
        dup_job = email_service.enqueue_order_shipped_email(
            db,
            order=order_obj,
            tracking_code="BR987654321BR",
            tracking_carrier="Correios SEDEX",
        )
        assert dup_job is None
        db.rollback()

        # 3) Webhook REFUNDED -> envia order_refunded idempotente
        should_fail["value"] = True
        mp.payment("5550001", order_data, "refunded", date_last_updated="2025-01-10T17:35:00Z")
        wh_ref = customer.client.post(
            f"{WEBHOOK_ROUTE}?type=payment&data.id=5550001",
            headers=_sign_mp_webhook("5550001"),
            json={"type": "payment", "data": {"id": "5550001"}},
        )
        assert wh_ref.status_code == 200, wh_ref.text
        assert wh_ref.json()["payment_status"] == "REFUNDED"

        # Duplicado de REFUNDED não reenvia
        calls_before_dup = len(resend_calls)
        wh_ref_dup = customer.client.post(
            f"{WEBHOOK_ROUTE}?type=payment&data.id=5550001",
            headers=_sign_mp_webhook("5550001"),
            json={"type": "payment", "data": {"id": "5550001"}},
        )
        assert wh_ref_dup.status_code == 200
        assert len(resend_calls) == calls_before_dup

        detail_final = admin_client.get(f"/api/v1/admin/orders/{order_id}").json()
        templates = {d["template_name"] for d in detail_final["email_deliveries"]}
        assert templates == {"order_paid", "order_shipped", "order_refunded"}
        refund = next(d for d in detail_final["email_deliveries"] if d["template_name"] == "order_refunded")
        assert "10/01/2025 às 14:35" in resend_calls[-1]["text"]
        should_fail["value"] = False
        retry = admin_client.post(f"/api/v1/admin/orders/{order_id}/emails/{refund['id']}/retry")
        assert retry.json()["status"] == "SENT"
        assert resend_calls[-1] == resend_calls[-2]
    finally:
        app.dependency_overrides.pop(get_email_provider_dep, None)


def test_shipped_email_failure_does_not_break_manual_fulfillment(
    customer: Customer,
    admin_client: TestClient,
    db: Session,
    mp: MercadoPagoAPI,  # noqa: F811
) -> None:
    def resend_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    provider = _make_resend_provider(resend_timeout)
    app.dependency_overrides[get_email_provider_dep] = lambda: provider
    try:
        address = make_address(db, customer.id)
        variant = make_variant(db, price_cents=5000, stock_qty=5)
        order_data = post_order(customer, address, [item(variant)]).json()
        order_id = order_data["id"]
        assert customer.client.post(PREFERENCE_ROUTE, json={"order_id": order_id}).status_code == 200

        mp.payment("5550002", order_data, "approved")
        assert (
            customer.client.post(
                f"{WEBHOOK_ROUTE}?type=payment&data.id=5550002",
                headers=_sign_mp_webhook("5550002"),
                json={"type": "payment", "data": {"id": "5550002"}},
            ).status_code
            == 200
        )
        assert (
            admin_client.patch(
                f"/api/v1/admin/orders/{order_id}/fulfillment",
                json={"fulfillment_status": "READY_TO_SHIP"},
            ).status_code
            == 200
        )

        ship_resp = admin_client.patch(
            f"/api/v1/admin/orders/{order_id}/fulfillment",
            json={
                "fulfillment_status": "SHIPPED",
                "tracking_code": "BR111222333BR",
                "tracking_carrier": "Jadlog",
            },
        )
        assert ship_resp.status_code == 200, ship_resp.text
        assert ship_resp.json()["fulfillment_status"] == "SHIPPED"
        shipped_delivery = next(
            d for d in ship_resp.json()["email_deliveries"] if d["template_name"] == "order_shipped"
        )
        assert shipped_delivery["status"] == "FAILED"
        assert "timed out" in (shipped_delivery["error_message"] or "").lower()
    finally:
        app.dependency_overrides.pop(get_email_provider_dep, None)


# --------------------------------------------------------------------------- #
# 5. Alembic downgrade -> upgrade + backfill test
# --------------------------------------------------------------------------- #


def test_alembic_stage11_downgrade_upgrade_and_backfill() -> None:
    require_test_database(engine.url, settings.database_url)
    alembic_cfg = AlembicConfig("alembic.ini")

    # Garante head atual
    alembic_command.upgrade(alembic_cfg, "head")
    # Volta para a revisão anterior (e58fa924bd31)
    require_test_database(engine.url, settings.database_url)
    alembic_command.downgrade(alembic_cfg, "e58fa924bd31")

    insp_down = inspect(engine)
    assert "email_verification_tokens" not in insp_down.get_table_names()
    assert "email_deliveries" not in insp_down.get_table_names()
    user_cols_down = {c["name"] for c in insp_down.get_columns("users")}
    assert "email_verified_at" not in user_cols_down

    # Insere um usuário legado antes da Etapa 11
    legacy_user_id = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, name, email, password_hash, role, is_active, is_primary_admin, token_version) "
                "VALUES (:id, 'Legado', :email, 'hash', 'customer', true, false, 1)"
            ),
            {"id": legacy_user_id, "email": f"legacy.{legacy_user_id.hex[:8]}@example.com"},
        )

    # Sobe novamente para head (Etapa 11) e verifica backfill + tabelas
    alembic_command.upgrade(alembic_cfg, "head")

    insp_up = inspect(engine)
    assert "email_verification_tokens" in insp_up.get_table_names()
    assert "email_deliveries" in insp_up.get_table_names()
    user_cols_up = {c["name"] for c in insp_up.get_columns("users")}
    assert "email_verified_at" in user_cols_up

    with engine.connect() as conn:
        verified_at = conn.execute(
            text("SELECT email_verified_at FROM users WHERE id = :id"),
            {"id": legacy_user_id},
        ).scalar_one()
    assert verified_at is not None


@pytest.mark.parametrize("url", [
    None,
    "postgresql://localhost/almofadas",
    "postgresql://db.neon.tech/almofadas_test",
    "postgresql://192.168.1.2/almofadas_test",
    "postgresql://127.0.0.1/almofadas_test?host=db.neon.tech",
    "postgresql://127.0.0.1/almofadas_test?dbname=production",
    "postgresql://127.0.0.1/contest",
])
def test_refuse_destructive_database_operations(monkeypatch, url):
    with monkeypatch.context() as patch:
        if url is None:
            patch.delenv("TEST_DATABASE_URL")
        else:
            patch.setenv("TEST_DATABASE_URL", url)
        with pytest.raises(RuntimeError, match="TEST_DATABASE_URL"):
            require_test_database()


REGISTER = {
    "name": "Cliente Teste", "email": "verification@example.com",
    "password": "Password123!", "cpf_cnpj": "12345678909", "phone": "11999990001",
}


def test_resend_failure_preserves_token_and_concurrent_verification(client, db, monkeypatch):
    requests = []

    def send(request):
        requests.append(request.content.decode())
        return httpx.Response(200 if len(requests) == 1 else 503, json={"id": "ok"})

    monkeypatch.setitem(app.dependency_overrides, get_email_provider_dep, lambda: _make_resend_provider(send))
    assert client.post("/api/v1/auth/register", json=REGISTER).status_code == 201
    token = re.search(r"token=([\w-]+)", requests[0]).group(1)
    assert client.post("/api/v1/auth/login", json={
        "email": REGISTER["email"], "password": REGISTER["password"],
    }).status_code == 200
    response = client.post("/api/v1/auth/resend-verification")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "email_provider_unavailable"
    assert all(token not in str(row.payload) for row in db.scalars(select(EmailDelivery)))
    failed_token = re.search(r"token=([\w-]+)", requests[1]).group(1)
    assert client.post("/api/v1/auth/verify-email", json={"token": failed_token}).status_code == 422

    def verify(_):
        return client.post("/api/v1/auth/verify-email", json={"token": token}).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(verify, range(2))) == [200, 422]
    assert client.post("/api/v1/auth/resend-verification").status_code == 409


def test_verify_rate_limit_precedes_sql_and_exposes_header(client, monkeypatch):
    from app.api.routes import auth

    monkeypatch.setattr(auth, "VERIFY_MAX_PER_IP", 1)
    path = "/api/v1/auth/verify-email"
    assert client.post(path, json={"token": "invalid"}).status_code == 422
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: object())
    response = client.post(path, json={"token": "other"}, headers={"Origin": "http://localhost:3000"})
    assert response.status_code == 429
    assert "Retry-After" in response.headers["access-control-expose-headers"]
    assert 0 < int(response.headers["retry-after"]) <= 900


def test_render_failure_does_not_rollback_registration(client, db, monkeypatch):
    def fail(**kwargs):
        raise UnicodeEncodeError("ascii", "á", 0, 1, "invalid")

    monkeypatch.setattr(email_service, "render_account_verification_email", fail)
    response = client.post("/api/v1/auth/register", json=REGISTER)
    assert response.status_code == 201
    assert db.get(User, uuid.UUID(response.json()["id"])) is not None
    assert db.scalar(select(EmailDelivery.status)) == EmailDeliveryStatus.FAILED


def test_hyphenated_key_never_reaches_logs_or_database(client, db, monkeypatch, caplog):
    secret = "re_abcdefghij-abcde12345"
    monkeypatch.setattr(settings, "resend_api_key", SecretStr(secret))
    assert sanitize_error_message(f"invalid {secret}") == "invalid [REDACTED]"

    def fail(request):
        return httpx.Response(400, json={"message": secret})

    monkeypatch.setitem(app.dependency_overrides, get_email_provider_dep,
                        lambda: _make_resend_provider(fail, api_key=secret))
    assert client.post("/api/v1/auth/register", json=REGISTER).status_code == 201
    assert "abcde12345" not in caplog.text
    assert db.scalar(select(EmailDelivery.error_message)) == "Resend HTTP 400"


@pytest.mark.parametrize("failure", ["timeout", "rejected", "stale"])
def test_retry_claim_and_provider_key(customer, admin_client, db, monkeypatch, failure):
    address = make_address(db, customer.id)
    variant = make_variant(db, price_cents=5000, stock_qty=5)
    order_id = uuid.UUID(post_order(customer, address, [item(variant)]).json()["id"])
    order = db.get(Order, order_id)
    job = email_service.enqueue_order_paid_email(db, order=order, provider_name="resend")
    db.commit()
    calls = []

    def send(request):
        calls.append((request.headers["Idempotency-Key"], request.content))
        if len(calls) == 1:
            if failure == "rejected":
                return httpx.Response(422)
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, json={"id": "sent"})

    provider = _make_resend_provider(send)
    monkeypatch.setitem(app.dependency_overrides, get_email_provider_dep, lambda: provider)
    assert email_service.dispatch_email_job(job, provider=provider) == EmailDeliveryStatus.FAILED
    delivery = db.get(EmailDelivery, job.delivery_id)
    assert delivery.last_error_uncertain == (failure != "rejected")
    path = f"/api/v1/admin/orders/{order_id}/emails/{delivery.id}/retry"
    if failure == "stale":
        delivery.status = EmailDeliveryStatus.PENDING
        delivery.last_error_uncertain = False
        db.commit()
        assert admin_client.post(path).status_code == 409
        delivery.last_attempt_at = datetime.now(UTC) - timedelta(minutes=3)
        db.commit()
        detail = admin_client.get(f"/api/v1/admin/orders/{order_id}").json()
        assert detail["email_deliveries"][0]["can_retry"] is True

    monkeypatch.setattr(settings, "frontend_url", "https://changed.example")
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: admin_client.post(path), range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert len(calls) == 2
    assert (calls[0][0] == calls[1][0]) == (failure != "rejected")
    assert calls[0][1] == calls[1][1]


def test_secondary_session_failure_is_contained(client, db, monkeypatch):
    def unavailable():
        raise RuntimeError("offline")

    monkeypatch.setattr(email_service, "SessionLocal", unavailable)
    assert client.post("/api/v1/auth/register", json=REGISTER).status_code == 201
    assert db.scalar(select(EmailDelivery.status)) == EmailDeliveryStatus.PENDING


def test_persistence_failure_after_acceptance_is_uncertain(client, db, monkeypatch):
    def accepted(request):
        return httpx.Response(200, json={"id": "x" * 256})

    monkeypatch.setitem(app.dependency_overrides, get_email_provider_dep,
                        lambda: _make_resend_provider(accepted))
    assert client.post("/api/v1/auth/register", json=REGISTER).status_code == 201
    delivery = db.scalar(select(EmailDelivery))
    assert delivery.status == EmailDeliveryStatus.FAILED
    assert delivery.last_error_uncertain
    assert not db.scalar(select(EmailVerificationToken.active))


def test_delayed_resend_cannot_replace_newer_link(client, db):
    assert client.post("/api/v1/auth/register", json=REGISTER).status_code == 201
    user = db.scalar(select(User))
    first, old_token = email_service.create_verification_token_and_enqueue(db, user=user)
    db.commit()
    second, new_token = email_service.create_verification_token_and_enqueue(db, user=user)
    db.commit()
    assert email_service.dispatch_email_job(second) == EmailDeliveryStatus.SENT
    assert email_service.dispatch_email_job(first) == EmailDeliveryStatus.SENT
    db.expire_all()
    assert not old_token.active
    assert new_token.active


def test_resend_uses_longest_retry_after_and_expires_buckets(monkeypatch):
    from fastapi import HTTPException
    from app.api.routes import auth

    now = 1000.0
    monkeypatch.setattr(auth, "time", type("Clock", (), {"monotonic": lambda: now}))
    monkeypatch.setattr(auth, "_next_cleanup", 0.0)
    auth._check_rate_limit(("ip", "localhost", 1))
    now += 10.5
    auth._check_rate_limit(("user", "one", 1))
    now += 0.2
    with pytest.raises(HTTPException) as caught:
        auth._check_rate_limit(("ip", "localhost", 1), ("user", "one", 1))
    assert caught.value.headers["Retry-After"] == "900"
    now += 901
    auth._check_rate_limit(("user", "two", 1))
    assert list(auth._hits) == [("user", "two")]
