from datetime import timedelta
import io

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import create_access_token, verify_password
from app.models.user import User, UserRole
from scripts.create_admin import create_admin_user, main as create_admin_main

REGISTER_PAYLOAD = {
    "name": "Maria Silva",
    "email": "maria@example.com",
    "password": "StrongPassword123!",
    "cpf_cnpj": "12345678901",
    "phone": "11999990000",
}


def test_register_creates_customer_with_hashed_password(
    client: TestClient, db: Session
) -> None:
    response = client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD)
    assert response.status_code == 201
    data = response.json()
    assert set(data.keys()) == {
        "id",
        "name",
        "email",
        "role",
        "is_primary_admin",
        "email_verified",
        "email_verified_at",
    }
    assert data["is_primary_admin"] is False
    assert data["email_verified"] is False
    assert data["email_verified_at"] is None
    assert data["email"] == "maria@example.com"
    assert data["role"] == "customer"
    assert "access_token" not in data
    assert "password" not in data

    user = db.scalar(select(User).where(User.email == "maria@example.com"))
    assert user is not None
    assert user.role == UserRole.CUSTOMER
    assert user.password_hash != REGISTER_PAYLOAD["password"]
    assert user.password_hash.startswith("$argon2")
    assert verify_password(REGISTER_PAYLOAD["password"], user.password_hash)


def test_register_rejects_duplicate_email(client: TestClient) -> None:
    first = client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD)
    assert first.status_code == 201

    second = client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD)
    assert second.status_code == 409


def test_register_rejects_duplicate_document_with_different_format(client: TestClient) -> None:
    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    duplicate = {**REGISTER_PAYLOAD, "email": "outra@example.com", "cpf_cnpj": "123.456.789-01"}
    response = client.post("/api/v1/auth/register", json=duplicate)
    assert response.status_code == 409
    assert response.json()["detail"] == "CPF or CNPJ already registered"


def test_register_rejects_duplicate_email_case_insensitive(client: TestClient) -> None:
    assert client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD).status_code == 201
    duplicate = {**REGISTER_PAYLOAD, "email": "MARIA@example.com", "cpf_cnpj": "98765432100"}
    assert client.post("/api/v1/auth/register", json=duplicate).status_code == 409


def test_register_rejects_role_injection(client: TestClient, db: Session) -> None:
    malicious_payload = {**REGISTER_PAYLOAD, "role": "admin"}
    response = client.post("/api/v1/auth/register", json=malicious_payload)
    assert response.status_code == 422

    user = db.scalar(select(User).where(User.email == REGISTER_PAYLOAD["email"]))
    assert user is None


def test_login_sets_httponly_cookie_without_jwt_in_json(client: TestClient) -> None:
    client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD)

    response = client.post(
        "/api/v1/auth/login",
        json={
            "email": REGISTER_PAYLOAD["email"],
            "password": REGISTER_PAYLOAD["password"],
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body.keys()) == {
        "id",
        "name",
        "email",
        "role",
        "is_primary_admin",
        "email_verified",
        "email_verified_at",
    }
    assert body["is_primary_admin"] is False
    assert body["email_verified"] is False
    assert body["email_verified_at"] is None
    assert body["email"] == REGISTER_PAYLOAD["email"]
    assert body["role"] == "customer"
    assert "access_token" not in body
    assert "token" not in body

    set_cookie = response.headers.get("set-cookie", "")
    assert "access_token=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie.lower() or "samesite=lax" in set_cookie.lower()


def test_login_invalid_credentials_returns_401_without_cookie(
    client: TestClient,
) -> None:
    client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD)

    wrong_pw = client.post(
        "/api/v1/auth/login",
        json={"email": REGISTER_PAYLOAD["email"], "password": "WrongPassword!"},
    )
    assert wrong_pw.status_code == 401
    assert "access_token=" not in wrong_pw.headers.get("set-cookie", "")

    unknown_email = client.post(
        "/api/v1/auth/login",
        json={"email": "naoexiste@example.com", "password": "StrongPassword123!"},
    )
    assert unknown_email.status_code == 401
    assert "access_token=" not in unknown_email.headers.get("set-cookie", "")


def test_me_and_logout_flow(client: TestClient, db: Session) -> None:
    # Unauthenticated
    assert client.get("/api/v1/auth/me").status_code == 401

    # Register & login
    client.post("/api/v1/auth/register", json=REGISTER_PAYLOAD)
    login_resp = client.post(
        "/api/v1/auth/login",
        json={
            "email": REGISTER_PAYLOAD["email"],
            "password": REGISTER_PAYLOAD["password"],
        },
    )
    assert login_resp.status_code == 200

    # Authenticated /me
    me_resp = client.get("/api/v1/auth/me")
    assert me_resp.status_code == 200
    assert me_resp.json()["email"] == REGISTER_PAYLOAD["email"]
    assert me_resp.json()["role"] == "customer"

    # Logout clears cookie
    logout_resp = client.post("/api/v1/auth/logout")
    assert logout_resp.status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401

    # Invalid JWT returns 401
    client.cookies.set("access_token", "invalid.jwt.token")
    assert client.get("/api/v1/auth/me").status_code == 401

    # Expired JWT returns 401
    user = db.scalar(select(User).where(User.email == REGISTER_PAYLOAD["email"]))
    assert user is not None
    expired_token = create_access_token(
        user_id=user.id,
        role=user.role.value,
        expires_delta=timedelta(seconds=-10),
    )
    client.cookies.set("access_token", expired_token)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_create_admin_script_provisions_and_prevents_duplicate(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = create_admin_user(
        db,
        name="Admin Loja",
        email="admin@loja.com",
        password="AdminPassword123!",
        cpf_cnpj="12345678000199",
        phone="11988887777",
    )
    assert admin.role == UserRole.ADMIN
    assert verify_password("AdminPassword123!", admin.password_hash)

    # CLI returns non-zero on duplicate email
    monkeypatch.setenv("ADMIN_PASSWORD", "AdminPassword123!")
    exit_code = create_admin_main(
        [
            "--name",
            "Admin Duplicate",
            "--email",
            "admin@loja.com",
            "--cpf-cnpj",
            "12345678000199",
            "--phone",
            "11988887777",
        ]
    )
    assert exit_code == 1


ADMIN_CLI_ARGS = [
    "--name", "Admin CLI",
    "--email", "cli-admin@loja.com",
    "--cpf-cnpj", "12345678000199",
    "--phone", "11988887777",
]


def test_create_admin_cli_rejects_password_argument() -> None:
    with pytest.raises(SystemExit) as exc_info:
        create_admin_main([*ADMIN_CLI_ARGS, "--password", "AdminPassword123!"])
    assert exc_info.value.code == 2  # argparse: argumento não reconhecido


def test_create_admin_cli_reads_password_from_stdin(
    db: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr("sys.stdin", io.StringIO("StdinPassword123!\n"))

    assert create_admin_main([*ADMIN_CLI_ARGS, "--password-stdin"]) == 0
    assert "StdinPassword123!" not in capsys.readouterr().out

    admin = db.scalar(select(User).where(User.email == "cli-admin@loja.com"))
    assert admin is not None
    assert admin.role == UserRole.ADMIN
    assert verify_password("StdinPassword123!", admin.password_hash)


def test_create_admin_cli_interactive_uses_hidden_prompt(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    prompts = iter(["PromptPassword123!", "PromptPassword123!"])
    monkeypatch.setattr("scripts.create_admin.getpass", lambda _prompt: next(prompts))

    assert create_admin_main(ADMIN_CLI_ARGS) == 0
    admin = db.scalar(select(User).where(User.email == "cli-admin@loja.com"))
    assert admin is not None
    assert verify_password("PromptPassword123!", admin.password_hash)


def test_create_admin_cli_rejects_mismatched_confirmation(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    prompts = iter(["PromptPassword123!", "Different123!"])
    monkeypatch.setattr("scripts.create_admin.getpass", lambda _prompt: next(prompts))

    assert create_admin_main(ADMIN_CLI_ARGS) == 1
    assert db.scalar(select(User).where(User.email == "cli-admin@loja.com")) is None


def test_create_admin_cli_fails_without_tty_or_password_source(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))  # não é TTY

    assert create_admin_main(ADMIN_CLI_ARGS) == 1
    assert db.scalar(select(User).where(User.email == "cli-admin@loja.com")) is None


def test_create_admin_cli_enforces_min_password_length(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADMIN_PASSWORD", "curta")

    assert create_admin_main(ADMIN_CLI_ARGS) == 1
    assert db.scalar(select(User).where(User.email == "cli-admin@loja.com")) is None
