"""Testes da Etapa 7C-1: Gestão de Equipe (Admin Principal), revogação de sessão e troca de senha."""

import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import create_access_token, decode_access_token, hash_password
from app.main import app
from app.models.user import User, UserRole
from scripts.create_admin import create_admin_user

PRIMARY_EMAIL = "dono@loja.com"
PRIMARY_PASSWORD = "PrimaryPassword123!"
STAFF_EMAIL = "equipe@loja.com"
STAFF_PASSWORD = "StaffPassword123!"
CUSTOMER_EMAIL = "cliente@example.com"
CUSTOMER_PASSWORD = "CustomerPassword123!"


def _create_primary_admin(db: Session, email: str = PRIMARY_EMAIL) -> User:
    return create_admin_user(
        db,
        name="Dono da Loja",
        email=email,
        password=PRIMARY_PASSWORD,
        cpf_cnpj="12345678000199",
        phone="11988887777",
    )


def _create_staff_admin(
    db: Session,
    *,
    name: str = "Funcionário 1",
    email: str = STAFF_EMAIL,
    password: str = STAFF_PASSWORD,
    is_active: bool = True,
) -> User:
    staff = User(
        name=name,
        email=email.strip().lower(),
        password_hash=hash_password(password),
        cpf_cnpj=None,
        phone=None,
        role=UserRole.ADMIN,
        is_active=is_active,
        is_primary_admin=False,
        token_version=1,
    )
    db.add(staff)
    db.commit()
    db.refresh(staff)
    return staff


def _create_customer(db: Session, email: str = CUSTOMER_EMAIL) -> User:
    customer = User(
        name="Cliente Comum",
        email=email.strip().lower(),
        password_hash=hash_password(CUSTOMER_PASSWORD),
        cpf_cnpj="12345678901",
        phone="11977776666",
        role=UserRole.CUSTOMER,
        is_active=True,
        is_primary_admin=False,
        token_version=1,
    )
    db.add(customer)
    db.commit()
    db.refresh(customer)
    return customer


def _login_client(email: str, password: str) -> TestClient:
    c = TestClient(app)
    resp = c.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return c


def test_create_admin_script_sets_primary_admin_true(db: Session) -> None:
    admin = _create_primary_admin(db)
    assert admin.email_verified_at is not None
    assert admin.role == UserRole.ADMIN
    assert admin.is_active is True
    assert admin.is_primary_admin is True
    assert admin.token_version == 1


def test_db_check_constraint_forbids_customer_as_primary_admin(db: Session) -> None:
    invalid_user = User(
        name="Cliente Invalido",
        email="invalid-primary@example.com",
        password_hash=hash_password("StrongPassword123!"),
        cpf_cnpj="99988877766",
        phone="11966665555",
        role=UserRole.CUSTOMER,
        is_active=True,
        is_primary_admin=True,
    )
    db.add(invalid_user)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_auth_me_and_login_expose_is_primary_admin_without_sensitive_fields(
    db: Session,
) -> None:
    _create_primary_admin(db)
    _create_staff_admin(db)
    _create_customer(db)

    with _login_client(PRIMARY_EMAIL, PRIMARY_PASSWORD) as primary_client:
        me = primary_client.get("/api/v1/auth/me")
        assert me.status_code == 200
        body = me.json()
        assert body["is_primary_admin"] is True
        assert "password_hash" not in body
        assert "token_version" not in body

    with _login_client(STAFF_EMAIL, STAFF_PASSWORD) as staff_client:
        me = staff_client.get("/api/v1/auth/me")
        assert me.status_code == 200
        body = me.json()
        assert body["role"] == "admin"
        assert body["is_primary_admin"] is False
        assert "password_hash" not in body
        assert "token_version" not in body

    with _login_client(CUSTOMER_EMAIL, CUSTOMER_PASSWORD) as customer_client:
        me = customer_client.get("/api/v1/auth/me")
        assert me.status_code == 200
        body = me.json()
        assert body["role"] == "customer"
        assert body["is_primary_admin"] is False


def test_admin_team_access_control_401_and_403(client: TestClient, db: Session) -> None:
    _create_primary_admin(db)
    staff = _create_staff_admin(db)
    _create_customer(db)

    endpoints = [
        ("GET", "/api/v1/admin/team", None),
        (
            "POST",
            "/api/v1/admin/team",
            {
                "name": "Novo Membro",
                "email": "novo@loja.com",
                "password": "NewPassword123!",
            },
        ),
        ("PATCH", f"/api/v1/admin/team/{staff.id}", {"name": "Alterado"}),
        (
            "POST",
            f"/api/v1/admin/team/{staff.id}/reset-password",
            {"new_password": "ResetPassword123!"},
        ),
    ]

    # Sem login -> 401
    for method, url, payload in endpoints:
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 401, f"{method} {url} expected 401, got {resp.status_code}"

    # Cliente -> 403 com primary_admin_required
    with _login_client(CUSTOMER_EMAIL, CUSTOMER_PASSWORD) as customer_client:
        for method, url, payload in endpoints:
            resp = customer_client.request(method, url, json=payload)
            assert resp.status_code == 403, f"{method} {url} expected 403, got {resp.status_code}"
            assert resp.json()["detail"]["code"] == "primary_admin_required"

    # Funcionário admin (is_primary_admin=False) -> 403 com primary_admin_required
    with _login_client(STAFF_EMAIL, STAFF_PASSWORD) as staff_client:
        for method, url, payload in endpoints:
            resp = staff_client.request(method, url, json=payload)
            assert resp.status_code == 403, f"{method} {url} expected 403, got {resp.status_code}"
            assert resp.json()["detail"]["code"] == "primary_admin_required"


def test_list_team_returns_only_admins_ordered_correctly(db: Session) -> None:
    primary = _create_primary_admin(db)
    staff_a = _create_staff_admin(db, name="Ana", email="ana@loja.com", is_active=True)
    staff_b = _create_staff_admin(db, name="Bruno", email="bruno@loja.com", is_active=False)
    _create_customer(db)

    with _login_client(PRIMARY_EMAIL, PRIMARY_PASSWORD) as primary_client:
        resp = primary_client.get("/api/v1/admin/team")
        assert resp.status_code == 200
        items = resp.json()
        assert [item["id"] for item in items] == [
            str(primary.id),
            str(staff_a.id),
            str(staff_b.id),
        ]
        for item in items:
            assert set(item.keys()) == {
                "id",
                "name",
                "email",
                "is_active",
                "is_primary_admin",
                "created_at",
                "updated_at",
            }
            assert "password_hash" not in item
            assert "token_version" not in item


def test_create_team_member_forces_non_primary_and_rejects_injection(db: Session) -> None:
    _create_primary_admin(db)

    with _login_client(PRIMARY_EMAIL, PRIMARY_PASSWORD) as primary_client:
        # Tentativa de injetar is_primary_admin=True -> 422
        injected_primary = primary_client.post(
            "/api/v1/admin/team",
            json={
                "name": "Injetado",
                "email": "injetado@loja.com",
                "password": "ValidPassword123!",
                "is_primary_admin": True,
            },
        )
        assert injected_primary.status_code == 422

        # Tentativa de injetar role -> 422
        injected_role = primary_client.post(
            "/api/v1/admin/team",
            json={
                "name": "Injetado Role",
                "email": "injetado2@loja.com",
                "password": "ValidPassword123!",
                "role": "admin",
            },
        )
        assert injected_role.status_code == 422

        # Senha só de espaços -> 422
        blank_pw = primary_client.post(
            "/api/v1/admin/team",
            json={
                "name": "Espaco",
                "email": "espaco@loja.com",
                "password": "        ",
            },
        )
        assert blank_pw.status_code == 422

        # Criação válida com normalização de e-mail
        created = primary_client.post(
            "/api/v1/admin/team",
            json={
                "name": "  Carla Operacao  ",
                "email": "  CARLA@LOJA.COM ",
                "password": "CarlaPassword123!",
            },
        )
        assert created.status_code == 201
        data = created.json()
        assert data["name"] == "Carla Operacao"
        assert data["email"] == "carla@loja.com"
        assert data["is_active"] is True
        assert data["is_primary_admin"] is False
        assert "password_hash" not in data
        assert "token_version" not in data

        # Segundo funcionário também sem CPF/CNPJ não conflita no índice único
        created_second = primary_client.post(
            "/api/v1/admin/team",
            json={
                "name": "Diego Operacao",
                "email": "diego@loja.com",
                "password": "DiegoPassword123!",
            },
        )
        assert created_second.status_code == 201

    user = db.scalar(select(User).where(User.email == "carla@loja.com"))
    assert user is not None
    assert user.role == UserRole.ADMIN
    assert user.email_verified_at is not None
    assert user.is_primary_admin is False
    assert user.is_active is True


def test_create_team_member_409_on_duplicate_admin_or_customer_email(db: Session) -> None:
    _create_primary_admin(db)
    _create_staff_admin(db, email="staff@loja.com")
    customer = _create_customer(db, email="cliente@example.com")
    original_customer_hash = customer.password_hash

    with _login_client(PRIMARY_EMAIL, PRIMARY_PASSWORD) as primary_client:
        # Conflito com outro admin (variação de maiúsculas/espaços)
        dup_admin = primary_client.post(
            "/api/v1/admin/team",
            json={
                "name": "Duplicado Admin",
                "email": "  STAFF@LOJA.COM  ",
                "password": "AnotherPassword123!",
            },
        )
        assert dup_admin.status_code == 409
        assert dup_admin.json()["detail"]["code"] == "email_already_exists"

        # Conflito com cliente existente (variação de maiúsculas/espaços)
        dup_customer = primary_client.post(
            "/api/v1/admin/team",
            json={
                "name": "Duplicado Cliente",
                "email": "  CLIENTE@EXAMPLE.COM ",
                "password": "AnotherPassword123!",
            },
        )
        assert dup_customer.status_code == 409
        assert dup_customer.json()["detail"]["code"] == "email_already_exists"

    # Garante que a conta do cliente não foi promovida nem teve senha sobrescrita
    db.expire_all()
    refreshed_customer = db.get(User, customer.id)
    assert refreshed_customer is not None
    assert refreshed_customer.role == UserRole.CUSTOMER
    assert refreshed_customer.password_hash == original_customer_hash


def test_deactivation_immediately_revokes_token_and_blocks_login_until_reactivated(
    db: Session,
) -> None:
    _create_primary_admin(db)
    staff = _create_staff_admin(db)

    with (
        _login_client(PRIMARY_EMAIL, PRIMARY_PASSWORD) as primary_client,
        _login_client(STAFF_EMAIL, STAFF_PASSWORD) as staff_client,
    ):
        # Antes de desativar: funcionário acessa /auth/me e rotas /admin/... normalmente
        assert staff_client.get("/api/v1/auth/me").status_code == 200
        assert staff_client.get("/api/v1/admin/orders").status_code == 200

        # Admin principal desativa o funcionário
        patch_resp = primary_client.patch(
            f"/api/v1/admin/team/{staff.id}",
            json={"is_active": False, "name": "Funcionário Desativado"},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["is_active"] is False
        assert patch_resp.json()["name"] == "Funcionário Desativado"

        # Token já emitido do funcionário falha imediatamente com 401
        assert staff_client.get("/api/v1/auth/me").status_code == 401
        assert staff_client.get("/api/v1/admin/orders").status_code == 401

        # Novo login do funcionário bloqueado com 401 consistente
        with TestClient(app) as fresh_client:
            blocked_login = fresh_client.post(
                "/api/v1/auth/login",
                json={"email": STAFF_EMAIL, "password": STAFF_PASSWORD},
            )
            assert blocked_login.status_code == 401
            assert blocked_login.json()["detail"] == "Invalid email or password"

        # Reativação volta a permitir novo login (mas token antigo continua revogado!)
        reactivate = primary_client.patch(
            f"/api/v1/admin/team/{staff.id}",
            json={"is_active": True},
        )
        assert reactivate.status_code == 200
        assert reactivate.json()["is_active"] is True

        # Token emitido antes da desativação continua inválido (token_version mudou)
        assert staff_client.get("/api/v1/auth/me").status_code == 401

        # Novo login volta a funcionar
        with _login_client(STAFF_EMAIL, STAFF_PASSWORD) as relogged_staff:
            assert relogged_staff.get("/api/v1/auth/me").status_code == 200
            assert relogged_staff.get("/api/v1/admin/orders").status_code == 200


def test_primary_admin_protections_and_404_for_customer_or_missing(db: Session) -> None:
    primary = _create_primary_admin(db)
    second_primary = create_admin_user(
        db,
        name="Outro Dono",
        email="dono2@loja.com",
        password=PRIMARY_PASSWORD,
        cpf_cnpj="22345678000199",
        phone="11988887778",
        is_primary_admin=True,
    )
    customer = _create_customer(db)
    unknown_id = uuid.uuid4()

    with _login_client(PRIMARY_EMAIL, PRIMARY_PASSWORD) as primary_client:
        # Proibir autodesativação
        self_deactivate = primary_client.patch(
            f"/api/v1/admin/team/{primary.id}",
            json={"is_active": False},
        )
        assert self_deactivate.status_code == 400
        assert self_deactivate.json()["detail"]["code"] == "cannot_deactivate_primary_admin"

        # Proibir desativação de outro primary admin
        other_primary_deactivate = primary_client.patch(
            f"/api/v1/admin/team/{second_primary.id}",
            json={"is_active": False},
        )
        assert other_primary_deactivate.status_code == 400
        assert (
            other_primary_deactivate.json()["detail"]["code"]
            == "cannot_deactivate_primary_admin"
        )

        # Proibir reset de senha próprio e de outro primary admin
        self_reset = primary_client.post(
            f"/api/v1/admin/team/{primary.id}/reset-password",
            json={"new_password": "NewPrimaryPassword123!"},
        )
        assert self_reset.status_code == 400
        assert self_reset.json()["detail"]["code"] == "cannot_reset_primary_admin_password"

        other_primary_reset = primary_client.post(
            f"/api/v1/admin/team/{second_primary.id}/reset-password",
            json={"new_password": "NewPrimaryPassword123!"},
        )
        assert other_primary_reset.status_code == 400
        assert (
            other_primary_reset.json()["detail"]["code"]
            == "cannot_reset_primary_admin_password"
        )

        # 404 para ID de cliente e ID inexistente (PATCH e reset-password)
        for target_id in (customer.id, unknown_id):
            assert (
                primary_client.patch(
                    f"/api/v1/admin/team/{target_id}",
                    json={"name": "Hack"},
                ).status_code
                == 404
            )
            assert (
                primary_client.post(
                    f"/api/v1/admin/team/{target_id}/reset-password",
                    json={"new_password": "HackPassword123!"},
                ).status_code
                == 404
            )


def test_reset_password_revokes_staff_session_and_allows_new_password(db: Session) -> None:
    _create_primary_admin(db)
    staff = _create_staff_admin(db)

    with (
        _login_client(PRIMARY_EMAIL, PRIMARY_PASSWORD) as primary_client,
        _login_client(STAFF_EMAIL, STAFF_PASSWORD) as staff_client,
    ):
        assert staff_client.get("/api/v1/auth/me").status_code == 200

        reset_resp = primary_client.post(
            f"/api/v1/admin/team/{staff.id}/reset-password",
            json={"new_password": "BrandNewStaffPassword123!"},
        )
        assert reset_resp.status_code == 200

        # Sessão antiga do funcionário cai imediatamente
        assert staff_client.get("/api/v1/auth/me").status_code == 401

        # Senha antiga falha no login
        with TestClient(app) as c:
            assert (
                c.post(
                    "/api/v1/auth/login",
                    json={"email": STAFF_EMAIL, "password": STAFF_PASSWORD},
                ).status_code
                == 401
            )

        # Nova senha funciona no login
        with _login_client(STAFF_EMAIL, "BrandNewStaffPassword123!") as new_staff_client:
            me = new_staff_client.get("/api/v1/auth/me")
            assert me.status_code == 200
            assert me.json()["email"] == STAFF_EMAIL


def test_change_password_validates_current_revokes_old_sessions_and_keeps_current_session(
    db: Session,
) -> None:
    _create_primary_admin(db)
    staff = _create_staff_admin(db)

    with (
        _login_client(STAFF_EMAIL, STAFF_PASSWORD) as device_a,
        _login_client(STAFF_EMAIL, STAFF_PASSWORD) as device_b,
    ):
        # Senha atual incorreta -> 400
        wrong_current = device_a.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "WrongPassword123!",
                "new_password": "NewPassword456!",
            },
        )
        assert wrong_current.status_code == 400
        assert wrong_current.json()["detail"]["code"] == "invalid_current_password"

        # Nova senha igual à atual -> 400
        same_pw = device_a.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": STAFF_PASSWORD,
                "new_password": STAFF_PASSWORD,
            },
        )
        assert same_pw.status_code == 400
        assert same_pw.json()["detail"]["code"] == "same_password"

        # Troca válida no device_a
        change_resp = device_a.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": STAFF_PASSWORD,
                "new_password": "RotatedPassword789!",
            },
        )
        assert change_resp.status_code == 200
        assert change_resp.json()["email"] == STAFF_EMAIL
        assert change_resp.json()["is_primary_admin"] is False
        assert "access_token=" in change_resp.headers.get("set-cookie", "")

        # device_a continua autenticado com o novo cookie reemitido
        assert device_a.get("/api/v1/auth/me").status_code == 200

        # device_b (sessão antiga) foi imediatamente revogado
        assert device_b.get("/api/v1/auth/me").status_code == 401

        # Verifica token_version incrementado no banco e no JWT
        db.expire_all()
        refreshed = db.get(User, staff.id)
        assert refreshed is not None
        assert refreshed.token_version == 2
        cookie_token = device_a.cookies.get("access_token")
        assert cookie_token is not None
        assert decode_access_token(cookie_token)["tv"] == 2

        # Token forjado com tv antigo ou sem tv falha com 401
        stale_token = create_access_token(
            user_id=staff.id,
            role=staff.role.value,
            token_version=1,
        )
        device_b.cookies.set("access_token", stale_token)
        assert device_b.get("/api/v1/auth/me").status_code == 401


def test_change_password_rejects_user_deactivated_before_update_and_signs_returning_version(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import update as sa_update

    from app.api.deps import get_current_user
    from app.api.routes import auth as auth_routes

    staff = _create_staff_admin(db)
    original_hash = staff.password_hash

    # 1) Simula usuário desativado entre get_current_user e o lock/update em change_password
    db.execute(
        sa_update(User).where(User.id == staff.id).values(is_active=False)
    )
    db.commit()

    app.dependency_overrides[get_current_user] = lambda: staff
    try:
        with TestClient(app) as c:
            resp = c.post(
                "/api/v1/auth/change-password",
                json={
                    "current_password": STAFF_PASSWORD,
                    "new_password": "ShouldNotApply123!",
                },
            )
            assert resp.status_code == 401
            assert "access_token=" not in resp.headers.get("set-cookie", "")
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    db.expire_all()
    still_inactive = db.get(User, staff.id)
    assert still_inactive is not None
    assert still_inactive.password_hash == original_hash
    assert still_inactive.token_version == 1

    # 2) Reativa com token_version=4 e confirma que o cookie usa o valor do UPDATE ... RETURNING
    # sem reler user.token_version após o commit (mesmo que outro commit altere o banco depois).
    db.execute(
        sa_update(User).where(User.id == staff.id).values(is_active=True, token_version=4)
    )
    db.commit()

    signed_versions: list[int] = []
    real_create_access_token = auth_routes.create_access_token

    def _spy_create_access_token(*args, **kwargs):
        signed_versions.append(kwargs["token_version"])
        return real_create_access_token(*args, **kwargs)

    monkeypatch.setattr(auth_routes, "create_access_token", _spy_create_access_token)

    with _login_client(STAFF_EMAIL, STAFF_PASSWORD) as staff_client:
        signed_versions.clear()
        resp = staff_client.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": STAFF_PASSWORD,
                "new_password": "AtomicPassword456!",
            },
        )
        assert resp.status_code == 200
        assert signed_versions == [5]
        cookie_token = staff_client.cookies.get("access_token")
        assert cookie_token is not None
        assert decode_access_token(cookie_token)["tv"] == 5

    db.expire_all()
    updated_staff = db.get(User, staff.id)
    assert updated_staff is not None
    assert updated_staff.token_version == 5


def test_atomic_token_version_increment_on_deactivation_and_reset_password(
    db: Session,
) -> None:
    from sqlalchemy import update as sa_update

    _create_primary_admin(db)
    staff = _create_staff_admin(db)

    # Avança token_version diretamente no banco para verificar incremento SQL atômico (+1)
    db.execute(
        sa_update(User).where(User.id == staff.id).values(token_version=7)
    )
    db.commit()

    with _login_client(PRIMARY_EMAIL, PRIMARY_PASSWORD) as primary_client:
        deactivate_resp = primary_client.patch(
            f"/api/v1/admin/team/{staff.id}",
            json={"is_active": False},
        )
        assert deactivate_resp.status_code == 200

        db.expire_all()
        after_deactivate = db.get(User, staff.id)
        assert after_deactivate is not None
        assert after_deactivate.is_active is False
        assert after_deactivate.token_version == 8

        # Segunda desativação quando já inativo não incrementa novamente
        deactivate_again = primary_client.patch(
            f"/api/v1/admin/team/{staff.id}",
            json={"is_active": False},
        )
        assert deactivate_again.status_code == 200
        db.expire_all()
        assert db.get(User, staff.id).token_version == 8  # type: ignore[union-attr]

        # Reset de senha incrementa atomicamente no SQL de 8 -> 9
        reset_resp = primary_client.post(
            f"/api/v1/admin/team/{staff.id}/reset-password",
            json={"new_password": "AtomicResetPassword999!"},
        )
        assert reset_resp.status_code == 200
        db.expire_all()
        after_reset = db.get(User, staff.id)
        assert after_reset is not None
        assert after_reset.token_version == 9


def test_change_password_rejects_stale_identity_map_after_concurrent_reset(
    db: Session,
) -> None:
    from fastapi import Depends
    from sqlalchemy import text as sa_text

    from app.api.deps import get_current_user
    from app.db.session import engine, get_db

    staff = _create_staff_admin(db)
    reset_password_hash = hash_password("ConcurrentAdminReset999!")

    # Simula exatamente o cenário de corrida com identity map quente:
    # 1) get_current_user carrega `User` na sessão `db` do request (token_version=1, hash antigo).
    # 2) Antes do handler executar o lock FOR UPDATE, outra transação faz commit de um reset
    #    (alterando password_hash e incrementando token_version para 2).
    def _stale_current_user(req_db: Session = Depends(get_db)) -> User:
        loaded = req_db.get(User, staff.id)
        assert loaded is not None
        assert loaded.token_version == 1
        with engine.begin() as other_conn:
            other_conn.execute(
                sa_text(
                    "UPDATE users "
                    "SET password_hash = :new_hash, token_version = token_version + 1 "
                    "WHERE id = :uid"
                ),
                {"new_hash": reset_password_hash, "uid": staff.id},
            )
        # `loaded` ainda está no identity map de `req_db` com token_version=1 e hash antigo.
        return loaded

    app.dependency_overrides[get_current_user] = _stale_current_user
    try:
        with TestClient(app) as c:
            resp = c.post(
                "/api/v1/auth/change-password",
                json={
                    "current_password": STAFF_PASSWORD,
                    "new_password": "ShouldNotOverwriteReset123!",
                },
            )
            assert resp.status_code == 401
            assert "access_token=" not in resp.headers.get("set-cookie", "")
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    # Garante que o hash do reset concorrente e token_version=2 permaneceram intactos
    db.expire_all()
    refreshed = db.get(User, staff.id)
    assert refreshed is not None
    assert refreshed.password_hash == reset_password_hash
    assert refreshed.token_version == 2
