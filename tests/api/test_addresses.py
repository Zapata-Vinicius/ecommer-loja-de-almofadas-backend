"""Testes HTTP do CRUD mínimo de endereços (/api/v1/addresses)."""

from collections.abc import Callable, Generator
import itertools
from typing import Any
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.main import app
from app.models.address import Address
from scripts.create_admin import create_admin_user

PASSWORD = "CustomerPassword123!"
_seq = itertools.count(1)


class Customer:
    def __init__(self, client: TestClient, user_id: uuid.UUID, email: str) -> None:
        self.client = client
        self.id = user_id
        self.email = email


def valid_payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "zip_code": "01001-000",
        "street": "Praca da Se",
        "number": "100",
        "complement": "Apto 12",
        "neighborhood": "Se",
        "city": "Sao Paulo",
        "state": "sp",
        "is_default": False,
    }
    data.update(overrides)
    return data


@pytest.fixture
def make_customer() -> Generator[Callable[[], Customer], None, None]:
    clients: list[TestClient] = []

    def _make() -> Customer:
        n = next(_seq)
        client = TestClient(app)
        clients.append(client)
        email = f"addr.cliente{n}.{uuid.uuid4().hex[:8]}@example.com"
        cpf = f"{uuid.uuid4().int % 10**11:011d}"
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "name": f"Cliente Endereco {n}",
                "email": email,
                "password": PASSWORD,
                "cpf_cnpj": cpf,
                "phone": "11999990000",
            },
        )
        assert reg.status_code == 201, reg.text
        login = client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": PASSWORD},
        )
        assert login.status_code == 200, login.text
        return Customer(client, uuid.UUID(login.json()["id"]), email)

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
        name="Admin Enderecos",
        email="admin.addresses@example.com",
        password="AdminPassword123!",
        cpf_cnpj="11222333000181",
        phone="11988887777",
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={
                "email": "admin.addresses@example.com",
                "password": "AdminPassword123!",
            },
        )
        assert resp.status_code == 200
        yield client


# --------------------------------------------------------------------------- #
# Auth / RBAC (401 / 403)
# --------------------------------------------------------------------------- #


def test_unauthenticated_requests_return_401(client: TestClient) -> None:
    random_id = uuid.uuid4()
    assert client.get("/api/v1/addresses").status_code == 401
    assert client.post("/api/v1/addresses", json=valid_payload()).status_code == 401
    assert client.delete(f"/api/v1/addresses/{random_id}").status_code == 401


def test_invalid_token_returns_401(client: TestClient) -> None:
    client.cookies.set(settings.cookie_name, "not-a-valid-jwt")
    random_id = uuid.uuid4()
    assert client.get("/api/v1/addresses").status_code == 401
    assert client.post("/api/v1/addresses", json=valid_payload()).status_code == 401
    assert client.delete(f"/api/v1/addresses/{random_id}").status_code == 401


def test_admin_user_forbidden_returns_403(admin_client: TestClient) -> None:
    random_id = uuid.uuid4()
    assert admin_client.get("/api/v1/addresses").status_code == 403
    assert admin_client.post("/api/v1/addresses", json=valid_payload()).status_code == 403
    assert admin_client.delete(f"/api/v1/addresses/{random_id}").status_code == 403


# --------------------------------------------------------------------------- #
# Validação (422)
# --------------------------------------------------------------------------- #


def test_create_rejects_extra_fields_like_user_id(customer: Customer) -> None:
    resp = customer.client.post(
        "/api/v1/addresses",
        json=valid_payload(user_id=str(uuid.uuid4())),
    )
    assert resp.status_code == 422

    resp_unknown = customer.client.post(
        "/api/v1/addresses",
        json=valid_payload(extra_field="nao-permitido"),
    )
    assert resp_unknown.status_code == 422


@pytest.mark.parametrize(
    "bad_zip",
    ["", "   ", "123", "01001-00A", "010010009", "0100-1000"],
)
def test_create_rejects_invalid_zip_code(customer: Customer, bad_zip: str) -> None:
    resp = customer.client.post(
        "/api/v1/addresses",
        json=valid_payload(zip_code=bad_zip),
    )
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "bad_state",
    ["", "  ", "S", "XX", "ZZ", "Sao Paulo", "12"],
)
def test_create_rejects_invalid_state(customer: Customer, bad_state: str) -> None:
    resp = customer.client.post(
        "/api/v1/addresses",
        json=valid_payload(state=bad_state),
    )
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "field",
    ["street", "number", "neighborhood", "city"],
)
@pytest.mark.parametrize("bad_value", ["", "   "])
def test_create_rejects_blank_required_fields(
    customer: Customer, field: str, bad_value: str
) -> None:
    resp = customer.client.post(
        "/api/v1/addresses",
        json=valid_payload(**{field: bad_value}),
    )
    assert resp.status_code == 422


def test_delete_rejects_invalid_uuid(customer: Customer) -> None:
    resp = customer.client.delete("/api/v1/addresses/not-a-uuid")
    assert resp.status_code == 422


# --------------------------------------------------------------------------- #
# Fluxo feliz: criação, normalização, is_default, listagem e exclusão
# --------------------------------------------------------------------------- #


def test_create_normalizes_fields_and_hides_user_id(
    customer: Customer, db: Session
) -> None:
    resp = customer.client.post(
        "/api/v1/addresses",
        json=valid_payload(
            zip_code=" 01001-000 ",
            street="  Av. Paulista  ",
            number=" 1578 ",
            complement="   ",
            neighborhood=" Bela Vista ",
            city=" Sao Paulo ",
            state=" sp ",
        ),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()

    assert "user_id" not in body
    assert body["zip_code"] == "01001000"
    assert body["street"] == "Av. Paulista"
    assert body["number"] == "1578"
    assert body["complement"] is None
    assert body["neighborhood"] == "Bela Vista"
    assert body["city"] == "Sao Paulo"
    assert body["state"] == "SP"
    assert body["is_default"] is False

    saved = db.get(Address, uuid.UUID(body["id"]))
    assert saved is not None
    assert saved.user_id == customer.id


def test_is_default_switches_only_for_current_user(
    make_customer: Callable[[], Customer], db: Session
) -> None:
    alice = make_customer()
    bob = make_customer()

    bob_addr = bob.client.post(
        "/api/v1/addresses",
        json=valid_payload(street="Rua do Bob", is_default=True),
    )
    assert bob_addr.status_code == 201
    bob_addr_id = uuid.UUID(bob_addr.json()["id"])

    alice_first = alice.client.post(
        "/api/v1/addresses",
        json=valid_payload(street="Rua A", is_default=True),
    )
    assert alice_first.status_code == 201
    alice_first_id = uuid.UUID(alice_first.json()["id"])

    alice_second = alice.client.post(
        "/api/v1/addresses",
        json=valid_payload(street="Rua B", is_default=True),
    )
    assert alice_second.status_code == 201
    alice_second_id = uuid.UUID(alice_second.json()["id"])

    db.expire_all()
    assert db.get(Address, alice_first_id).is_default is False  # type: ignore[union-attr]
    assert db.get(Address, alice_second_id).is_default is True  # type: ignore[union-attr]
    assert db.get(Address, bob_addr_id).is_default is True  # type: ignore[union-attr]


def test_list_and_delete_own_addresses(customer: Customer, db: Session) -> None:
    empty_resp = customer.client.get("/api/v1/addresses")
    assert empty_resp.status_code == 200
    assert empty_resp.json() == []

    first = customer.client.post(
        "/api/v1/addresses",
        json=valid_payload(street="Secundario", is_default=False),
    )
    second = customer.client.post(
        "/api/v1/addresses",
        json=valid_payload(street="Principal", is_default=True),
    )
    assert first.status_code == 201
    assert second.status_code == 201

    list_resp = customer.client.get("/api/v1/addresses")
    assert list_resp.status_code == 200
    items = list_resp.json()
    assert len(items) == 2
    assert items[0]["id"] == second.json()["id"]
    assert items[0]["is_default"] is True
    assert items[1]["id"] == first.json()["id"]

    del_resp = customer.client.delete(f"/api/v1/addresses/{first.json()['id']}")
    assert del_resp.status_code == 204
    assert del_resp.content == b""

    db.expire_all()
    assert db.get(Address, uuid.UUID(first.json()["id"])) is None
    remaining = customer.client.get("/api/v1/addresses").json()
    assert [item["id"] for item in remaining] == [second.json()["id"]]


# --------------------------------------------------------------------------- #
# Isolamento / IDOR (404)
# --------------------------------------------------------------------------- #


def test_idor_isolation_between_customers(
    make_customer: Callable[[], Customer], db: Session
) -> None:
    alice = make_customer()
    bob = make_customer()

    alice_resp = alice.client.post(
        "/api/v1/addresses",
        json=valid_payload(street="Rua Privada da Alice"),
    )
    assert alice_resp.status_code == 201
    alice_addr_id = alice_resp.json()["id"]

    # Bob não vê o endereço de Alice no GET
    bob_list = bob.client.get("/api/v1/addresses")
    assert bob_list.status_code == 200
    assert bob_list.json() == []

    # Bob tentando apagar endereço de Alice recebe 404 e registro permanece
    bob_del = bob.client.delete(f"/api/v1/addresses/{alice_addr_id}")
    assert bob_del.status_code == 404

    db.expire_all()
    still_exists = db.scalar(
        select(Address).where(Address.id == uuid.UUID(alice_addr_id))
    )
    assert still_exists is not None
    assert still_exists.user_id == alice.id


def test_delete_nonexistent_address_returns_404(customer: Customer) -> None:
    resp = customer.client.delete(f"/api/v1/addresses/{uuid.uuid4()}")
    assert resp.status_code == 404
