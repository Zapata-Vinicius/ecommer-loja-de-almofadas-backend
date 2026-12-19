"""Testes completos da Etapa 12: recuperação de senha (Esqueci minha senha)."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
import json
import re
import secrets
from typing import Any
from urllib.parse import parse_qs, urlsplit

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
import httpx
import jwt
from pydantic import ValidationError
import pytest
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.api.routes import auth as auth_routes
from app.core.config import Settings, settings
from app.core import security
from app.core.security import create_access_token, decode_access_token
from app.db.session import SessionLocal, engine, get_db
from app.main import app
from app.models.email import EmailDelivery, EmailDeliveryStatus, PasswordResetToken
from app.models.user import User, UserRole
from app.services import email_service
from app.services.email import ResendEmailProvider, get_email_provider_dep
from app.services.email.templates import render_password_reset_email
from tests.database_guard import require_test_database

STRONG_SECRET = secrets.token_urlsafe(64)
GENERIC_FORGOT_DETAIL = (
    "Se existir uma conta com este e-mail, enviaremos as instruções de redefinição."
)
REGISTER_PAYLOAD = {
    "name": "Cliente Reset",
    "email": "reset.cliente@example.com",
    "password": "OldPassword123!",
    "cpf_cnpj": "12345678909",
    "phone": "11999990001",
}


def _extract_token_from_url(url: str) -> str:
    parsed = urlsplit(url)
    assert parsed.path == "/reset-password"
    assert parsed.query == ""
    return parse_qs(parsed.fragment)["token"][0]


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


@pytest.fixture(autouse=True)
def no_transaction_during_resend(monkeypatch: pytest.MonkeyPatch):
    sessions: ContextVar[list[Session] | None] = ContextVar("reset_email_sessions", default=None)
    observed: list[bool] = []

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


# --------------------------------------------------------------------------- #
# 1. Config & Template
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("minutes", [4, 0, -10, 1441])
def test_password_reset_expire_minutes_rejects_out_of_range(minutes: int) -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env="development",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=False,
            password_reset_expire_minutes=minutes,
        )


@pytest.mark.parametrize("minutes", [5, 60, 1440])
def test_password_reset_expire_minutes_accepts_valid_range(minutes: int) -> None:
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="development",
        jwt_secret_key=STRONG_SECRET,
        cookie_secure=False,
        password_reset_expire_minutes=minutes,
    )
    assert cfg.password_reset_expire_minutes == minutes


def test_password_reset_template_escapes_html_and_includes_validity_and_ignore_notice() -> None:
    rendered = render_password_reset_email(
        user_name='<script>alert("xss")</script>',
        reset_url='https://loja.example.com/reset-password#token=abc&x="1"',
        expire_minutes=60,
    )
    assert rendered.template_name == "password_reset"
    assert "<script>" not in rendered.html
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in rendered.html
    assert "60 minutos" in rendered.html
    assert "60 minutos" in rendered.text
    assert "ignorar este e-mail" in rendered.html.lower()
    assert "ignorar este e-mail" in rendered.text.lower()
    assert rendered.action_url == 'https://loja.example.com/reset-password#token=abc&x="1"'


# --------------------------------------------------------------------------- #
# 2. Anti-enumeração & validação de entrada
# --------------------------------------------------------------------------- #


def test_forgot_password_anti_enumeration_and_invalid_email(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(request.content.decode()))
        return httpx.Response(200, json={"id": "msg_1"})

    monkeypatch.setitem(
        app.dependency_overrides,
        get_email_provider_dep,
        lambda: _make_resend_provider(handler),
    )

    # E-mail inexistente -> 200 genérico, nenhum token/e-mail enviado
    resp_missing = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "nao.existe@example.com"},
    )
    assert resp_missing.status_code == 200
    assert resp_missing.json() == {"detail": GENERIC_FORGOT_DETAIL}
    assert len(sent_payloads) == 0
    assert db.scalar(select(PasswordResetToken)) is None

    # Usuário inativo -> 200 genérico, nenhum token/e-mail enviado
    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    sent_payloads.clear()
    user = db.scalar(select(User).where(User.email == REGISTER_PAYLOAD["email"]))
    assert user is not None
    user.is_active = False
    db.commit()

    resp_inactive = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": REGISTER_PAYLOAD["email"]},
    )
    assert resp_inactive.status_code == 200
    assert resp_inactive.json() == {"detail": GENERIC_FORGOT_DETAIL}
    assert len(sent_payloads) == 0
    assert db.scalar(select(PasswordResetToken)) is None

    # Formato de e-mail inválido -> 422
    resp_invalid = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "invalido-sem-arroba"},
    )
    assert resp_invalid.status_code == 422


# --------------------------------------------------------------------------- #
# 3. Fluxo completo, JWT invalidation, sub-second login, email_verified_at
# --------------------------------------------------------------------------- #


def test_full_password_reset_flow_invalidates_old_jwt_and_verifies_email(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_requests.append(json.loads(request.content.decode()))
        return httpx.Response(200, json={"id": f"re_{len(sent_requests)}"})

    monkeypatch.setitem(
        app.dependency_overrides,
        get_email_provider_dep,
        lambda: _make_resend_provider(handler),
    )

    # Cadastra usuário (email_verified_at inicia NULL) e faz login
    reg = client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD)
    assert reg.status_code == 201
    assert reg.json()["email_verified_at"] is None
    sent_requests.clear()

    fixed = (datetime.now(UTC) - timedelta(seconds=1)).replace(microsecond=100000)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz)

    monkeypatch.setattr(security, "datetime", Clock)
    monkeypatch.setattr(auth_routes, "datetime", Clock)
    login_old = client.post(
        "/api/v1/auth/login",
        json={
            "email": REGISTER_PAYLOAD["email"],
            "password": REGISTER_PAYLOAD["password"],
        },
    )
    assert login_old.status_code == 200
    old_jwt = client.cookies.get(settings.cookie_name)
    assert old_jwt is not None
    assert client.get("/api/v1/auth/me").status_code == 200

    # Solicita recuperação de senha
    forgot = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": REGISTER_PAYLOAD["email"].upper()},
    )
    assert forgot.status_code == 200
    assert forgot.json() == {"detail": GENERIC_FORGOT_DETAIL}
    assert len(sent_requests) == 1

    text_body = sent_requests[0]["text"]
    match = re.search(r"http://localhost:3000/reset-password#token=[\w-]+", text_body)
    assert match is not None
    raw_token = _extract_token_from_url(match.group(0))

    # Garante que o token puro não está armazenado em nenhuma tabela
    token_row = db.scalar(select(PasswordResetToken))
    assert token_row is not None
    assert token_row.token_hash != raw_token
    assert token_row.token_hash == email_service.hash_verification_token(raw_token)
    assert token_row.used_at is None

    delivery = db.scalar(
        select(EmailDelivery).where(EmailDelivery.template_name == "password_reset")
    )
    assert delivery is not None
    assert delivery.status == EmailDeliveryStatus.SENT
    assert raw_token not in json.dumps(delivery.payload)

    # Executa reset-password
    fixed = fixed.replace(microsecond=500000)
    reset = client.post(
        "/api/v1/auth/reset-password",
        json={"token": raw_token, "new_password": "NewStrongPassword456!"},
    )
    assert reset.status_code == 200
    assert reset.json() == {
        "reset": True,
        "detail": "Senha redefinida com sucesso.",
    }

    assert settings.cookie_name not in client.cookies
    assert "max-age=0" in reset.headers["set-cookie"].lower()

    # Sessão antiga (JWT anterior) deve ser imediatamente rejeitada
    client.cookies.set(settings.cookie_name, old_jwt)
    assert client.get("/api/v1/auth/me").status_code == 401
    client.cookies.clear()

    # Usuário deve ter password_changed_at e email_verified_at preenchidos
    db.expire_all()
    user = db.scalar(select(User).where(User.email == REGISTER_PAYLOAD["email"]))
    assert user is not None
    assert user.password_changed_at == fixed
    assert user.email_verified_at is not None

    # Login com senha antiga falha
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": REGISTER_PAYLOAD["email"], "password": REGISTER_PAYLOAD["password"]},
        ).status_code
        == 401
    )

    # Login imediato com nova senha funciona e /me retorna 200
    fixed = fixed.replace(microsecond=900000)
    login_new = client.post(
        "/api/v1/auth/login",
        json={"email": REGISTER_PAYLOAD["email"], "password": "NewStrongPassword456!"},
    )
    assert login_new.status_code == 200
    assert login_new.json()["email_verified"] is True
    before = decode_access_token(old_jwt)
    after = decode_access_token(client.cookies[settings.cookie_name])
    assert before["iat"] == after["iat"] == int(user.password_changed_at.timestamp())
    assert after["tv"] == before["tv"] + 1
    assert client.get("/api/v1/auth/me").status_code == 200

    # Reutilizar o mesmo token deve falhar com 422 invalid_or_expired_reset_token
    reuse = client.post(
        "/api/v1/auth/reset-password",
        json={"token": raw_token, "new_password": "AnotherPassword789!"},
    )
    assert reuse.status_code == 422
    assert reuse.json()["detail"]["code"] == "invalid_or_expired_reset_token"


def test_jwt_password_changed_at_rejects_older_iat_and_allows_same_second_subsecond_login(
    client: TestClient, db: Session
) -> None:
    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    user = db.scalar(select(User).where(User.email == REGISTER_PAYLOAD["email"]))
    assert user is not None

    # Simula password_changed_at com microsegundos altos (.999999) no segundo atual
    now = datetime.now(UTC)
    user.password_changed_at = now.replace(microsecond=999999)
    db.commit()

    # Token emitido 2 segundos ANTES de password_changed_at (mesmo com token_version igual!) -> 401
    older_iat = int(now.timestamp()) - 2
    old_payload = {
        "sub": str(user.id),
        "role": user.role.value,
        "tv": user.token_version,
        "iat": older_iat,
        "exp": older_iat + 3600,
    }
    old_token = jwt.encode(
        old_payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    client.cookies.set(settings.cookie_name, old_token)
    assert client.get("/api/v1/auth/me").status_code == 401

    # Token emitido NO MESMO SEGUNDO (iat truncado em segundos inteiros == int(password_changed_at)) -> 200
    same_second_token = create_access_token(
        user_id=user.id,
        role=user.role.value,
        token_version=user.token_version,
    )
    client.cookies.set(settings.cookie_name, same_second_token)
    assert client.get("/api/v1/auth/me").status_code == 200


@pytest.mark.parametrize("iat", [None, "invalid", True, [], {}])
def test_reject_missing_or_malformed_iat(client: TestClient, db: Session, iat: Any) -> None:
    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    user = db.scalars(select(User)).one()
    claims = decode_access_token(create_access_token(user.id, user.role.value, user.token_version))
    if iat is None:
        del claims["iat"]
    else:
        claims["iat"] = iat
    token = jwt.encode(
        claims, settings.jwt_secret_key.get_secret_value(), algorithm=settings.jwt_algorithm
    )
    client.cookies.set(settings.cookie_name, token)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_inactive_user_cannot_consume_valid_link(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    user = db.scalars(select(User)).one()
    original_hash = user.password_hash
    links = []

    def capture(job, *, provider):
        links.append(job.reset_url)

    monkeypatch.setattr(email_service, "dispatch_email_job", capture)
    response = client.post("/api/v1/auth/forgot-password", json={"email": user.email})
    assert response.status_code == 200
    raw = _extract_token_from_url(links[0])
    # Desativação direta mantém o token pendente para testar a guarda da rota.
    user.is_active = False
    db.commit()
    result = client.post(
        "/api/v1/auth/reset-password", json={"token": raw, "new_password": "NewPassword123!"}
    )
    assert result.status_code == 422
    assert result.json()["detail"] == {
        "code": "invalid_or_expired_reset_token",
        "message": "Invalid or expired password reset token",
    }
    db.refresh(user)
    assert user.password_hash == original_hash
    assert user.email_verified_at is None
    assert user.password_changed_at is None
    assert db.scalars(select(PasswordResetToken)).one().used_at is None


@pytest.mark.parametrize("action", ["change", "admin_reset", "deactivate"])
def test_password_actions_revoke_pending_links(
    client: TestClient, db: Session, action: str
) -> None:
    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    target = db.scalars(select(User)).one()
    owner = User(
        name="Owner", email="owner@example.com", password_hash=target.password_hash,
        role=UserRole.ADMIN, is_primary_admin=True,
    )
    db.add(owner)
    if action != "change":
        target.role = UserRole.ADMIN
    db.flush()
    actor = target if action == "change" else owner
    client.cookies.set(settings.cookie_name, create_access_token(actor.id, actor.role.value))
    raw = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(minutes=30)
    for account, token in [(target, raw), (target, secrets.token_urlsafe(32)),
                           (owner, secrets.token_urlsafe(32))]:
        db.add(PasswordResetToken(
            user_id=account.id, token_hash=email_service.hash_verification_token(token),
            expires_at=expires,
        ))
    db.commit()
    original_version = target.token_version
    path = f"/api/v1/admin/team/{target.id}"
    password = {"new_password": "NewPassword123!"}
    if action == "change":
        result = client.post(
            "/api/v1/auth/change-password",
            json={**password, "current_password": REGISTER_PAYLOAD["password"]},
        )
    elif action == "admin_reset":
        result = client.post(f"{path}/reset-password", json=password)
    else:
        assert client.patch(path, json={"is_active": False}).status_code == 200
        result = client.patch(path, json={"is_active": True})
    assert result.status_code == 200, result.text
    db.refresh(target)
    assert target.is_active and target.token_version == original_version + 1
    links = db.scalars(select(PasswordResetToken).where(PasswordResetToken.user_id == target.id)).all()
    assert len(links) == 2 and all(link.used_at is not None for link in links)
    if action != "deactivate":
        assert all(link.used_at == target.password_changed_at for link in links)
    assert db.scalars(select(PasswordResetToken).where(PasswordResetToken.user_id == owner.id)).one().used_at is None
    rejected = client.post("/api/v1/auth/reset-password", json={"token": raw, **password})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == "invalid_or_expired_reset_token"


def test_reset_password_preserves_existing_email_verified_at(
    client: TestClient, db: Session
) -> None:
    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    user = db.scalar(select(User).where(User.email == REGISTER_PAYLOAD["email"]))
    assert user is not None
    original_verified_at = datetime(2026, 1, 10, 12, 0, 0, tzinfo=UTC)
    user.email_verified_at = original_verified_at
    raw_token = secrets.token_urlsafe(32)
    db.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=email_service.hash_verification_token(raw_token),
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    db.commit()

    resp = client.post(
        "/api/v1/auth/reset-password",
        json={"token": raw_token, "new_password": "NewStrongPassword456!"},
    )
    assert resp.status_code == 200
    db.expire_all()
    refreshed = db.get(User, user.id)
    assert refreshed is not None
    assert refreshed.email_verified_at == original_verified_at


# --------------------------------------------------------------------------- #
# 4. Token expirado, senha inválida, invalidação de demais tokens e concorrência
# --------------------------------------------------------------------------- #


def test_reset_password_rejects_expired_token_and_weak_passwords(
    client: TestClient, db: Session
) -> None:
    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    user = db.scalar(select(User).where(User.email == REGISTER_PAYLOAD["email"]))
    assert user is not None

    expired_raw = secrets.token_urlsafe(32)
    db.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=email_service.hash_verification_token(expired_raw),
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    )
    db.commit()

    expired_resp = client.post(
        "/api/v1/auth/reset-password",
        json={"token": expired_raw, "new_password": "ValidPassword123!"},
    )
    assert expired_resp.status_code == 422
    assert expired_resp.json()["detail"]["code"] == "invalid_or_expired_reset_token"

    # Senha curta (<8) e senha só de espaços -> 422
    for bad_pw in ("short", "        ", "   abc  "):
        bad_resp = client.post(
            "/api/v1/auth/reset-password",
            json={"token": "any-token", "new_password": bad_pw},
        )
        assert bad_resp.status_code == 422


def test_reset_password_invalidates_other_pending_tokens_and_handles_concurrency(
    client: TestClient, db: Session
) -> None:
    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    user = db.scalar(select(User).where(User.email == REGISTER_PAYLOAD["email"]))
    assert user is not None

    token_a = secrets.token_urlsafe(32)
    token_b = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(minutes=30)
    db.add_all(
        [
            PasswordResetToken(
                user_id=user.id,
                token_hash=email_service.hash_verification_token(token_a),
                expires_at=expires,
            ),
            PasswordResetToken(
                user_id=user.id,
                token_hash=email_service.hash_verification_token(token_b),
                expires_at=expires,
            ),
        ]
    )
    db.commit()

    # Concorrência com o mesmo token -> exatamente um 200 e um 422
    def do_reset(_: int) -> int:
        return client.post(
            "/api/v1/auth/reset-password",
            json={"token": token_a, "new_password": "ConcurrentPassword123!"},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(do_reset, range(2))) == [200, 422]

    # O outro token pendente (token_b) também foi invalidado
    resp_b = client.post(
        "/api/v1/auth/reset-password",
        json={"token": token_b, "new_password": "AnotherPassword123!"},
    )
    assert resp_b.status_code == 422
    assert resp_b.json()["detail"]["code"] == "invalid_or_expired_reset_token"


# --------------------------------------------------------------------------- #
# 5. Rate limit por IP + throttle silencioso por e-mail + falha do Resend
# --------------------------------------------------------------------------- #


def test_forgot_and_reset_rate_limit_by_ip_precedes_db(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(auth_routes, "FORGOT_PASSWORD_MAX_PER_IP", 1)
    monkeypatch.setattr(auth_routes, "RESET_PASSWORD_MAX_PER_IP", 1)

    # /forgot-password: 1ª passa, 2ª bloqueia ANTES do banco
    assert (
        client.post(
            "/api/v1/auth/forgot-password",
            json={"email": "someone@example.com"},
        ).status_code
        == 200
    )
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: object())
    limited_forgot = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "other@example.com"},
        headers={"Origin": "http://localhost:3000"},
    )
    assert limited_forgot.status_code == 429
    assert limited_forgot.json()["detail"]["code"] == "password_reset_rate_limited"
    assert 0 < int(limited_forgot.headers["retry-after"]) <= 900

    # /reset-password: restaura DB para a 1ª tentativa, depois bloqueia ANTES do banco
    monkeypatch.delitem(app.dependency_overrides, get_db, raising=False)
    assert (
        client.post(
            "/api/v1/auth/reset-password",
            json={"token": "invalid-token", "new_password": "ValidPassword123!"},
        ).status_code
        == 422
    )
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: object())
    limited_reset = client.post(
        "/api/v1/auth/reset-password",
        json={"token": "other-token", "new_password": "ValidPassword123!"},
        headers={"Origin": "http://localhost:3000"},
    )
    assert limited_reset.status_code == 429
    assert limited_reset.json()["detail"]["code"] == "password_reset_rate_limited"
    assert 0 < int(limited_reset.headers["retry-after"]) <= 900
    for response in (limited_forgot, limited_reset):
        exposed = response.headers["access-control-expose-headers"]
        assert "retry-after" in {name.strip().lower() for name in exposed.split(",")}


def test_forgot_password_silent_email_throttle(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal sent_count
        sent_count += 1
        return httpx.Response(200, json={"id": f"msg_{sent_count}"})

    monkeypatch.setitem(
        app.dependency_overrides,
        get_email_provider_dep,
        lambda: _make_resend_provider(handler),
    )

    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    sent_count = 0

    first = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": REGISTER_PAYLOAD["email"]},
    )
    second = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "  Reset.Cliente@Example.COM  "},
    )
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == {"detail": GENERIC_FORGOT_DETAIL}
    assert second.json() == {"detail": GENERIC_FORGOT_DETAIL}
    # Apenas 1 e-mail enviado e apenas 1 token criado devido ao throttle silencioso
    assert sent_count == 1
    assert len(db.scalars(select(PasswordResetToken)).all()) == 1


def test_resend_failure_does_not_break_forgot_password_or_invalidate_previous_tokens(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(auth_routes, "PASSWORD_RESET_EMAIL_THROTTLE_SECONDS", 0.0)
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content.decode()))
        if len(calls) == 1:
            return httpx.Response(200, json={"id": "msg_ok"})
        return httpx.Response(503, json={"message": "Resend unavailable"})

    monkeypatch.setitem(
        app.dependency_overrides,
        get_email_provider_dep,
        lambda: _make_resend_provider(handler),
    )

    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    calls.clear()

    # 1º pedido funciona
    r1 = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": REGISTER_PAYLOAD["email"]},
    )
    assert r1.status_code == 200
    first_url = re.search(
        r"http://localhost:3000/reset-password#token=[\w-]+", calls[0]["text"]
    )
    assert first_url is not None
    first_token = _extract_token_from_url(first_url.group(0))

    # 2º pedido falha no Resend -> ainda retorna 200 genérico e grava FAILED
    r2 = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": REGISTER_PAYLOAD["email"]},
    )
    assert r2.status_code == 200
    assert r2.json() == {"detail": GENERIC_FORGOT_DETAIL}

    deliveries = db.scalars(
        select(EmailDelivery)
        .where(EmailDelivery.template_name == "password_reset")
        .order_by(EmailDelivery.created_at.asc())
    ).all()
    assert [d.status for d in deliveries] == [
        EmailDeliveryStatus.SENT,
        EmailDeliveryStatus.FAILED,
    ]

    # O token anterior continua válido mesmo após a falha do Resend no 2º pedido
    reset = client.post(
        "/api/v1/auth/reset-password",
        json={"token": first_token, "new_password": "RecoveredPassword123!"},
    )
    assert reset.status_code == 200
    assert reset.json() == {"reset": True, "detail": "Senha redefinida com sucesso."}


# --------------------------------------------------------------------------- #
# 6. Alembic downgrade -1 -> upgrade head
# --------------------------------------------------------------------------- #


def test_alembic_stage12_downgrade_and_upgrade() -> None:
    require_test_database(engine.url, settings.database_url)
    alembic_cfg = AlembicConfig("alembic.ini")

    alembic_command.upgrade(alembic_cfg, "head")
    require_test_database(engine.url, settings.database_url)
    alembic_command.downgrade(alembic_cfg, "-1")

    insp_down = inspect(engine)
    assert "password_reset_tokens" not in insp_down.get_table_names()
    user_cols_down = {c["name"] for c in insp_down.get_columns("users")}
    assert "password_changed_at" not in user_cols_down

    alembic_command.upgrade(alembic_cfg, "head")

    insp_up = inspect(engine)
    assert "password_reset_tokens" in insp_up.get_table_names()
    token_cols = {c["name"] for c in insp_up.get_columns("password_reset_tokens")}
    assert {
        "id",
        "user_id",
        "token_hash",
        "expires_at",
        "used_at",
        "created_at",
    }.issubset(token_cols)
    user_cols_up = {c["name"] for c in insp_up.get_columns("users")}
    assert "password_changed_at" in user_cols_up
    table = "password_reset_tokens"
    assert any(
        fk["constrained_columns"] == ["user_id"]
        and fk["referred_table"] == "users"
        and fk["referred_columns"] == ["id"]
        and fk["options"].get("ondelete") == "CASCADE"
        for fk in insp_up.get_foreign_keys(table)
    )
    assert any(
        constraint["column_names"] == ["token_hash"]
        for constraint in insp_up.get_unique_constraints(table)
    )
    assert any(index["column_names"] == ["user_id"] for index in insp_up.get_indexes(table))
