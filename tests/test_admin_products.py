from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
from threading import Event
import uuid

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.main import app
from app.models.order import FulfillmentStatus, Order, OrderItem, PaymentStatus
from app.models.product import PrintMode, Product, ProductImage, ProductType, ProductVariant
from app.models.user import User
from app.services import admin_product_service
from app.services.storage_service import (
    LocalStorageAdapter,
    StorageAdapter,
    StorageError,
    get_storage_adapter_dep,
)
from scripts.create_admin import create_admin_user

CUSTOMER_PAYLOAD = {
    "name": "Maria Cliente",
    "email": "maria.cliente@example.com",
    "password": "CustomerPassword123!",
    "cpf_cnpj": "11122233344",
    "phone": "11966665555",
}

BASE_PRODUCT = {
    "slug": "xuxao-nuvem-140cm",
    "name": "Xuxão Nuvem 140cm",
    "product_type": "xuxao",
    "print_mode": "both",
    "description": "Xuxão macio com estampa pronta ou personalizada.",
    "customization_schema": {"allow_image_upload": True},
    "production_days": 4,
    "active": True,
}

BASE_VARIANT = {
    "sku": "XUX-NUV-140-MIC",
    "attributes": {"tamanho": "140x40", "tecido": "microfibra"},
    "price_cents": 12990,
    "stock_qty": 15,
    "weight_grams": 1100,
    "height_cm": 25,
    "width_cm": 40,
    "length_cm": 140,
    "active": True,
}


def _make_image_bytes(fmt: str = "PNG", size: tuple[int, int] = (32, 32)) -> bytes:
    buf = io.BytesIO()
    mode = "RGBA" if fmt in ("PNG", "WEBP") else "RGB"
    color = (120, 80, 200, 255) if mode == "RGBA" else (120, 80, 200)
    img = Image.new(mode, size, color)
    img.save(buf, format=fmt)
    return buf.getvalue()


def _login_as_admin(client: TestClient, db: Session) -> User:
    admin = create_admin_user(
        db,
        name="Admin Etapa6A",
        email="admin6a@catalogo.com",
        password="AdminPassword123!",
        cpf_cnpj="22333444000188",
        phone="11955554444",
    )
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "admin6a@catalogo.com", "password": "AdminPassword123!"},
    )
    assert resp.status_code == 200
    return admin


def _login_as_customer(client: TestClient) -> dict:
    from datetime import UTC, datetime
    from app.db.session import SessionLocal
    import uuid as _uuid

    reg = client.post("/api/v1/auth/register", json=CUSTOMER_PAYLOAD)
    assert reg.status_code == 201
    with SessionLocal() as session:
        user = session.get(User, _uuid.UUID(reg.json()["id"]))
        assert user is not None
        user.email_verified_at = datetime.now(UTC)
        session.commit()
    resp = client.post(
        "/api/v1/auth/login",
        json={
            "email": CUSTOMER_PAYLOAD["email"],
            "password": CUSTOMER_PAYLOAD["password"],
        },
    )
    assert resp.status_code == 200
    return reg.json()


class _FailingStorage(StorageAdapter):
    def __init__(self, *, fail_on: set[str]) -> None:
        self._fail_on = fail_on
        self._data: dict[str, bytes] = {}

    def save(self, file_key: str, data: bytes, content_type: str) -> str:
        if "save" in self._fail_on:
            raise StorageError("simulated save error")
        self._data[file_key] = data
        return file_key

    def exists(self, file_key: str) -> bool:
        if "exists" in self._fail_on:
            raise StorageError("simulated exists error")
        return file_key in self._data

    def read(self, file_key: str) -> bytes:
        if "read" in self._fail_on:
            raise StorageError("simulated read error")
        return self._data[file_key]

    def delete(self, file_key: str) -> None:
        if "delete" in self._fail_on:
            raise StorageError("simulated delete error")
        self._data.pop(file_key, None)


@pytest.fixture
def tmp_storage(tmp_path: Path):
    adapter = LocalStorageAdapter(tmp_path)
    app.dependency_overrides[get_storage_adapter_dep] = lambda: adapter
    try:
        yield adapter
    finally:
        app.dependency_overrides.pop(get_storage_adapter_dep, None)


def test_rbac_all_admin_product_and_image_endpoints(client: TestClient) -> None:
    pid = str(uuid.uuid4())
    vid = str(uuid.uuid4())
    iid = str(uuid.uuid4())
    png = _make_image_bytes("PNG")

    def _assert_status(expected: int) -> None:
        assert client.get("/api/v1/admin/products").status_code == expected
        assert client.get(f"/api/v1/admin/products/{pid}").status_code == expected
        assert client.post("/api/v1/admin/products", json=BASE_PRODUCT).status_code == expected
        assert client.patch(f"/api/v1/admin/products/{pid}", json={"name": "X"}).status_code == expected
        assert (
            client.post(f"/api/v1/admin/products/{pid}/variants", json=BASE_VARIANT).status_code
            == expected
        )
        assert (
            client.patch(
                f"/api/v1/admin/products/{pid}/variants/{vid}",
                json={"price_cents": 1000},
            ).status_code
            == expected
        )
        assert (
            client.post(
                f"/api/v1/admin/products/{pid}/images",
                files={"file": ("capa.png", png, "image/png")},
            ).status_code
            == expected
        )
        assert client.get(f"/api/v1/admin/products/{pid}/images/{iid}").status_code == expected
        assert client.delete(f"/api/v1/admin/products/{pid}/images/{iid}").status_code == expected

    _assert_status(401)
    _login_as_customer(client)
    _assert_status(403)


def test_admin_list_pagination_filters_and_like_escape(
    client: TestClient, db: Session
) -> None:
    _login_as_admin(client, db)

    p1 = {
        **BASE_PRODUCT,
        "slug": "almofada-100-algodao",
        "name": "Almofada 100% Algodão",
        "product_type": "almofada",
        "print_mode": "ready_made",
        "active": True,
    }
    p2 = {
        **BASE_PRODUCT,
        "slug": "xuxao-personalizado-vip",
        "name": "Xuxão Personalizado_VIP",
        "product_type": "xuxao",
        "print_mode": "custom",
        "active": False,
    }
    p3 = {
        **BASE_PRODUCT,
        "slug": "almofada-geometrica",
        "name": "Almofada Geométrica",
        "product_type": "almofada",
        "print_mode": "both",
        "active": True,
    }
    for payload in (p1, p2, p3):
        assert client.post("/api/v1/admin/products", json=payload).status_code == 201

    # Todos (ativos + inativos) com paginação
    page1 = client.get("/api/v1/admin/products?limit=2&offset=0").json()
    assert page1["total"] == 3
    assert page1["limit"] == 2
    assert page1["offset"] == 0
    assert len(page1["items"]) == 2

    page2 = client.get("/api/v1/admin/products?limit=2&offset=2").json()
    assert page2["total"] == 3
    assert len(page2["items"]) == 1

    # Filtros active, product_type, print_mode
    inactive = client.get("/api/v1/admin/products?active=false").json()
    assert inactive["total"] == 1
    assert inactive["items"][0]["slug"] == "xuxao-personalizado-vip"

    only_xuxao = client.get("/api/v1/admin/products?product_type=xuxao").json()
    assert only_xuxao["total"] == 1

    only_custom = client.get("/api/v1/admin/products?print_mode=custom").json()
    assert only_custom["total"] == 1

    # Escape de caracteres especiais LIKE (% e _)
    pct_search = client.get("/api/v1/admin/products", params={"q": "100%"}).json()
    assert pct_search["total"] == 1
    assert pct_search["items"][0]["slug"] == "almofada-100-algodao"

    underscore_search = client.get("/api/v1/admin/products", params={"q": "_VIP"}).json()
    assert underscore_search["total"] == 1
    assert underscore_search["items"][0]["slug"] == "xuxao-personalizado-vip"

    slug_search = client.get("/api/v1/admin/products", params={"q": "geometrica"}).json()
    assert slug_search["total"] == 1
    assert slug_search["items"][0]["slug"] == "almofada-geometrica"


def test_create_with_initial_variants_validations_and_conflicts(
    client: TestClient, db: Session
) -> None:
    _login_as_admin(client, db)

    # extra="forbid"
    extra_resp = client.post(
        "/api/v1/admin/products", json={**BASE_PRODUCT, "campo_desconhecido": 123}
    )
    assert extra_resp.status_code == 422

    # slug inválido
    bad_slug = client.post(
        "/api/v1/admin/products", json={**BASE_PRODUCT, "slug": "slug com espaço!"}
    )
    assert bad_slug.status_code == 422

    # price_cents <= 0 rejeitado
    bad_price = client.post(
        "/api/v1/admin/products",
        json={**BASE_PRODUCT, "variants": [{**BASE_VARIANT, "price_cents": 0}]},
    )
    assert bad_price.status_code == 422

    # Criação com normalização de slug (maiúsculas/espaços nas pontas) e variantes iniciais
    v_second = {**BASE_VARIANT, "sku": "XUX-NUV-140-LIN", "stock_qty": None}
    created = client.post(
        "/api/v1/admin/products",
        json={
            **BASE_PRODUCT,
            "slug": "  Xuxao-Nuvem-140cm  ",
            "variants": [BASE_VARIANT, v_second],
        },
    )
    assert created.status_code == 201
    prod = created.json()
    assert prod["slug"] == "xuxao-nuvem-140cm"
    assert len(prod["variants"]) == 2

    # Conflito de slug -> 409 estruturado
    dup_slug = client.post("/api/v1/admin/products", json=BASE_PRODUCT)
    assert dup_slug.status_code == 409
    assert dup_slug.json()["detail"]["code"] == "product_slug_exists"

    # Conflito de SKU -> 409 estruturado
    dup_sku = client.post(
        f"/api/v1/admin/products/{prod['id']}/variants", json=BASE_VARIANT
    )
    assert dup_sku.status_code == 409
    assert dup_sku.json()["detail"]["code"] == "variant_sku_exists"

    # PATCH variante com product_id errado -> 404 estruturado
    wrong_product = client.patch(
        f"/api/v1/admin/products/{uuid.uuid4()}/variants/{prod['variants'][0]['id']}",
        json={"price_cents": 15000},
    )
    assert wrong_product.status_code == 404
    assert wrong_product.json()["detail"]["code"] == "variant_not_found"


def test_inactive_variant_hidden_from_public_and_blocked_in_shipping_and_checkout(
    client: TestClient, db: Session
) -> None:
    admin = _login_as_admin(client, db)
    prod = client.post(
        "/api/v1/admin/products",
        json={
            **BASE_PRODUCT,
            "print_mode": "ready_made",
            "variants": [
                BASE_VARIANT,
                {**BASE_VARIANT, "sku": "XUX-NUV-140-INAT", "price_cents": 13990},
            ],
        },
    ).json()
    product_id = prod["id"]
    active_variant = prod["variants"][0]
    to_deactivate = prod["variants"][1]

    # Referencia variante em um pedido existente para provar que desativação preserva histórico
    order = Order(
        user_id=admin.id,
        shipping_address_snapshot={"zip_code": "01001-000", "city": "Sao Paulo"},
        subtotal_cents=13990,
        shipping_cents=1500,
        total_cents=15490,
        payment_status=PaymentStatus.PAID,
        fulfillment_status=FulfillmentStatus.PAID_IN_PRODUCTION,
    )
    db.add(order)
    db.flush()
    db.add(
        OrderItem(
            order_id=order.id,
            product_id=uuid.UUID(product_id),
            variant_id=uuid.UUID(to_deactivate["id"]),
            quantity=1,
            unit_price_cents=13990,
            product_name_snapshot=prod["name"],
            sku_snapshot=to_deactivate["sku"],
            variant_attributes_snapshot=to_deactivate["attributes"],
            print_mode_snapshot=PrintMode.READY_MADE,
        )
    )
    db.commit()

    # Desativa variante via PATCH canônico
    patch_resp = client.patch(
        f"/api/v1/admin/products/{product_id}/variants/{to_deactivate['id']}",
        json={"active": False},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["active"] is False

    # Admin continua vendo as 2 variantes
    admin_detail = client.get(f"/api/v1/admin/products/{product_id}").json()
    assert len(admin_detail["variants"]) == 2

    # Catálogo público vê apenas a variante ativa
    pub_list = client.get("/api/v1/products").json()
    assert len(pub_list) == 1
    assert [v["id"] for v in pub_list[0]["variants"]] == [active_variant["id"]]

    pub_detail = client.get(f"/api/v1/products/{prod['slug']}").json()
    assert [v["id"] for v in pub_detail["variants"]] == [active_variant["id"]]

    # Cotação de frete rejeita variante inativa -> 422
    quote = client.post(
        "/api/v1/shipping/quote",
        json={
            "dest_zip_code": "01001000",
            "items": [{"variant_id": to_deactivate["id"], "quantity": 1}],
        },
    )
    assert quote.status_code == 422
    assert quote.json()["detail"]["code"] == "product_unavailable"

    # Checkout como cliente rejeita variante inativa -> 422
    _login_as_customer(client)
    addr_resp = client.post(
        "/api/v1/addresses",
        json={
            "zip_code": "01001-000",
            "street": "Praça da Sé",
            "number": "100",
            "neighborhood": "Sé",
            "city": "São Paulo",
            "state": "SP",
        },
    )
    assert addr_resp.status_code == 201
    addr = addr_resp.json()
    checkout = client.post(
        "/api/v1/orders",
        json={
            "address_id": addr["id"],
            "shipping_service_code": "pac",
            "items": [
                {
                    "product_id": product_id,
                    "variant_id": to_deactivate["id"],
                    "quantity": 1,
                }
            ],
        },
    )
    assert checkout.status_code == 422
    assert checkout.json()["detail"]["code"] == "product_unavailable"


def test_product_images_upload_primary_serving_and_delete(
    client: TestClient, db: Session, tmp_storage: LocalStorageAdapter
) -> None:
    _login_as_admin(client, db)
    prod = client.post("/api/v1/admin/products", json=BASE_PRODUCT).json()
    product_id = prod["id"]

    # 1) Primeira imagem vira is_primary=True automaticamente (PNG)
    png_bytes = _make_image_bytes("PNG")
    up1 = client.post(
        f"/api/v1/admin/products/{product_id}/images",
        files={"file": ("frente.png", png_bytes, "image/png")},
        data={"alt_text": "Frente da almofada", "position": "1"},
    )
    assert up1.status_code == 201
    img1 = up1.json()
    assert img1["is_primary"] is True
    assert img1["alt_text"] == "Frente da almofada"
    assert img1["position"] == 1
    assert img1["url"] == f"/api/v1/admin/products/{product_id}/images/{img1['id']}"

    # Verifica arquivo salvo no storage sob prefixo catalog/products/{product_id}/
    img1_row = db.get(ProductImage, uuid.UUID(img1["id"]))
    assert img1_row is not None
    assert img1_row.file_key.startswith(f"catalog/products/{product_id}/")
    assert img1_row.file_key.endswith(".webp")
    assert img1_row.content_type == "image/webp"
    assert tmp_storage.exists(img1_row.file_key)

    # 2) Segunda imagem (JPEG) com is_primary=False
    jpg_bytes = _make_image_bytes("JPEG")
    up2 = client.post(
        f"/api/v1/admin/products/{product_id}/images",
        files={"file": ("verso.jpg", jpg_bytes, "image/jpeg")},
        data={"position": "0", "is_primary": "false"},
    )
    assert up2.status_code == 201
    img2 = up2.json()
    assert img2["is_primary"] is False

    # 3) Terceira imagem (WEBP) com is_primary=True assume a capa
    webp_bytes = _make_image_bytes("WEBP")
    up3 = client.post(
        f"/api/v1/admin/products/{product_id}/images",
        files={"file": ("detalhe.webp", webp_bytes, "image/webp")},
        data={"position": "2", "is_primary": "true"},
    )
    assert up3.status_code == 201
    img3 = up3.json()
    assert img3["is_primary"] is True

    # Catálogo público retorna imagens ordenadas (capa primeiro, depois position)
    pub = client.get(f"/api/v1/products/{prod['slug']}").json()
    assert [i["id"] for i in pub["images"]] == [img3["id"], img2["id"], img1["id"]]
    assert pub["images"][0]["url"] == f"/api/v1/products/{product_id}/images/{img3['id']}"

    # Serving público: Cache-Control no-cache + ETag + nosniff
    pub_img_resp = client.get(pub["images"][0]["url"])
    assert pub_img_resp.status_code == 200
    with Image.open(io.BytesIO(pub_img_resp.content)) as image:
        assert image.format == "WEBP"
    assert pub_img_resp.headers["content-type"] == "image/webp"
    assert pub_img_resp.headers["cache-control"] == "public, no-cache"
    assert pub_img_resp.headers["etag"] == f'"{img3["id"]}"'
    assert pub_img_resp.headers["content-disposition"] == "inline"
    assert pub_img_resp.headers["x-content-type-options"] == "nosniff"

    # Pré-visualização admin: Cache-Control no-store + nosniff
    admin_img_resp = client.get(f"/api/v1/admin/products/{product_id}/images/{img3['id']}")
    assert admin_img_resp.status_code == 200
    assert admin_img_resp.content == pub_img_resp.content
    assert admin_img_resp.headers["cache-control"] == "no-store"
    assert admin_img_resp.headers["x-content-type-options"] == "nosniff"

    # Desativar produto bloqueia serving público (404), mas mantém preview admin (200)
    assert (
        client.patch(f"/api/v1/admin/products/{product_id}", json={"active": False}).status_code
        == 200
    )
    assert client.get(f"/api/v1/products/{product_id}/images/{img3['id']}").status_code == 404
    assert (
        client.get(f"/api/v1/admin/products/{product_id}/images/{img3['id']}").status_code
        == 200
    )
    assert (
        client.patch(f"/api/v1/admin/products/{product_id}", json={"active": True}).status_code
        == 200
    )

    # Deletar capa (img3) remove do storage e promove próxima por position (img2, position=0)
    img3_key = db.get(ProductImage, uuid.UUID(img3["id"])).file_key
    del_resp = client.delete(f"/api/v1/admin/products/{product_id}/images/{img3['id']}")
    assert del_resp.status_code == 204
    assert not tmp_storage.exists(img3_key)
    assert db.get(ProductImage, uuid.UUID(img3["id"])) is None

    db.expire_all()
    promoted = db.scalar(
        select(ProductImage).where(
            ProductImage.product_id == uuid.UUID(product_id),
            ProductImage.is_primary.is_(True),
        )
    )
    assert promoted is not None
    assert str(promoted.id) == img2["id"]


def test_catalog_images_follow_variant_visibility(
    client: TestClient, db: Session, tmp_storage: LocalStorageAdapter
) -> None:
    _login_as_admin(client, db)
    product = client.post(
        "/api/v1/admin/products", json={**BASE_PRODUCT, "variants": [BASE_VARIANT]}
    ).json()
    other_product = client.post(
        "/api/v1/admin/products",
        json={
            **BASE_PRODUCT,
            "slug": "outra-almofada",
            "variants": [{**BASE_VARIANT, "sku": "OUTRA-ALMOFADA"}],
        },
    ).json()
    variant_id = product["variants"][0]["id"]
    upload_url = f"/api/v1/admin/products/{product['id']}/images"
    files = {"file": ("almofada.png", _make_image_bytes(), "image/png")}

    # variant_id pertencente a outro produto -> 404 variant_not_found sem gravar no storage
    other_var_resp = client.post(
        upload_url,
        files=files,
        data={"variant_id": other_product["variants"][0]["id"]},
    )
    assert other_var_resp.status_code == 404
    assert other_var_resp.json()["detail"]["code"] == "variant_not_found"

    # variant_id inexistente -> 404 variant_not_found sem gravar no storage
    missing_var_resp = client.post(
        upload_url,
        files=files,
        data={"variant_id": str(uuid.uuid4())},
    )
    assert missing_var_resp.status_code == 404
    assert missing_var_resp.json()["detail"]["code"] == "variant_not_found"
    saved_files_before = [p for p in tmp_storage.base_dir.rglob("*") if p.is_file()]
    assert saved_files_before == []

    # Upload geral (variant_id=None) e vinculado à variante ativa
    general = client.post(upload_url, files=files)
    linked = client.post(upload_url, files=files, data={"variant_id": variant_id})
    assert general.status_code == linked.status_code == 201
    assert general.json()["variant_id"] is None
    assert linked.json()["variant_id"] == variant_id

    # Admin retorna ambas com variant_id preenchido corretamente
    admin_detail = client.get(f"/api/v1/admin/products/{product['id']}").json()
    assert [img["variant_id"] for img in admin_detail["images"]] == [None, variant_id]

    # Catálogo público (GET /products e GET /products/{slug}) retorna ambas
    public_list = client.get("/api/v1/products").json()
    listed_product = next(p for p in public_list if p["id"] == product["id"])
    assert [img["variant_id"] for img in listed_product["images"]] == [None, variant_id]

    detail_url = f"/api/v1/products/{product['slug']}"
    images = client.get(detail_url).json()["images"]
    assert [image["variant_id"] for image in images] == [None, variant_id]
    public_photo = images[1]["url"]
    assert client.get(public_photo).headers["content-type"] == "image/webp"

    # Desativa a variante via PATCH -> foto vinculada some do catálogo público e retorna 404 no endpoint público
    deact = client.patch(
        f"/api/v1/admin/products/{product['id']}/variants/{variant_id}",
        json={"active": False},
    )
    assert deact.status_code == 200
    assert deact.json()["active"] is False

    public_list_after = client.get("/api/v1/products").json()
    listed_after = next(p for p in public_list_after if p["id"] == product["id"])
    assert [img["id"] for img in listed_after["images"]] == [general.json()["id"]]
    assert [image["id"] for image in client.get(detail_url).json()["images"]] == [
        general.json()["id"]
    ]
    assert client.get(public_photo).status_code == 404

    # Permanece acessível no endpoint admin com Cache-Control: no-store
    admin_photo_resp = client.get(linked.json()["url"])
    assert admin_photo_resp.status_code == 200
    assert admin_photo_resp.headers.get("cache-control") == "no-store"

    # Admin pode subir imagem vinculada a uma variante inativa (ex.: preparando cor antes de publicar)
    inactive_upload = client.post(
        upload_url,
        files=files,
        data={"variant_id": variant_id, "alt_text": "Prévia cor nova"},
    )
    assert inactive_upload.status_code == 201
    assert inactive_upload.json()["variant_id"] == variant_id
    assert client.get(inactive_upload.json()["url"]).status_code == 200
    assert [image["id"] for image in client.get(detail_url).json()["images"]] == [
        general.json()["id"]
    ]


def test_legacy_jpeg_from_storage_remains_readable_and_deletable(
    client: TestClient,
    db: Session,
    tmp_storage: LocalStorageAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login_as_admin(client, db)
    product = client.post("/api/v1/admin/products", json=BASE_PRODUCT).json()
    product_id = uuid.UUID(product["id"])
    key = f"catalog/products/{product_id}/legacy.jpg"
    jpeg = _make_image_bytes("JPEG")
    tmp_storage.save(key, jpeg, "image/jpeg")
    row = ProductImage(product_id=product_id, file_key=key, content_type="image/jpeg")
    db.add(row)
    db.commit()

    path = f"/api/v1/products/{product_id}/images/{row.id}"
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content == jpeg

    monkeypatch.setattr(settings, "storage_backend", "r2")
    monkeypatch.setattr(settings, "r2_public_base_url", "https://images.example.com")
    public = client.get(f"/api/v1/products/{product['slug']}").json()
    assert public["images"][0]["url"] == f"https://images.example.com/{key}"
    redirect = client.get(path, follow_redirects=False)
    assert redirect.status_code == 307
    assert redirect.headers["location"] == public["images"][0]["url"]
    assert redirect.content == b""
    assert client.delete(path.replace("/v1/", "/v1/admin/")).status_code == 204
    assert not tmp_storage.exists(key)


def test_slow_catalog_storage_does_not_block_health(
    client: TestClient, db: Session, tmp_storage: LocalStorageAdapter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login_as_admin(client, db)
    product = client.post("/api/v1/admin/products", json=BASE_PRODUCT).json()
    started = Event()
    release = Event()
    save = tmp_storage.save

    def slow_save(file_key, data, content_type):
        started.set()
        assert release.wait(10), "Timed out waiting to release storage"
        return save(file_key, data, content_type)

    monkeypatch.setattr(tmp_storage, "save", slow_save)
    with ThreadPoolExecutor(max_workers=2) as pool:
        upload = pool.submit(
            client.post,
            f"/api/v1/admin/products/{product['id']}/images",
            files={"file": ("cover.png", _make_image_bytes(), "image/png")},
        )
        try:
            assert started.wait(5), "Upload did not reach storage"
            assert pool.submit(client.get, "/health").result(timeout=5).status_code == 200
        finally:
            release.set()
        assert upload.result(timeout=5).status_code == 201


def test_image_upload_rejects_invalid_format_and_oversized_payload(
    client: TestClient, db: Session, tmp_storage: LocalStorageAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login_as_admin(client, db)
    prod = client.post("/api/v1/admin/products", json=BASE_PRODUCT).json()
    product_id = prod["id"]

    # Magic bytes falsos (texto com extensão .png) -> 400
    fake_png = client.post(
        f"/api/v1/admin/products/{product_id}/images",
        files={"file": ("malicioso.png", b"nao-eh-png", "image/png")},
    )
    assert fake_png.status_code == 400

    # Arquivo vazio -> 415
    empty = client.post(
        f"/api/v1/admin/products/{product_id}/images",
        files={"file": ("vazio.png", b"", "image/png")},
    )
    assert empty.status_code == 400

    # Acima do limite -> 413 (via middleware / leitura limitada)
    monkeypatch.setattr(settings, "upload_max_size_bytes", 128)
    big_png = _make_image_bytes("PNG", size=(200, 200))
    assert len(big_png) > 128
    oversized = client.post(
        f"/api/v1/admin/products/{product_id}/images",
        files={"file": ("grande.png", big_png, "image/png")},
    )
    assert oversized.status_code == 413


def test_storage_errors_return_503_without_corrupting_db(
    client: TestClient, db: Session
) -> None:
    _login_as_admin(client, db)
    prod = client.post("/api/v1/admin/products", json=BASE_PRODUCT).json()
    product_id = prod["id"]
    png_bytes = _make_image_bytes("PNG")

    # 1) Falha no save -> 503 e nenhum registro criado
    failing_save = _FailingStorage(fail_on={"save"})
    app.dependency_overrides[get_storage_adapter_dep] = lambda: failing_save
    try:
        resp = client.post(
            f"/api/v1/admin/products/{product_id}/images",
            files={"file": ("capa.png", png_bytes, "image/png")},
        )
        assert resp.status_code == 503
        assert resp.json()["detail"]["code"] == "storage_unavailable"
        assert (
            db.scalar(
                select(ProductImage.id).where(
                    ProductImage.product_id == uuid.UUID(product_id)
                )
            )
            is None
        )
    finally:
        app.dependency_overrides.pop(get_storage_adapter_dep, None)

    # 2) Salva com sucesso, depois falha no read (503) e no delete (503 mantendo registro intacto)
    flaky = _FailingStorage(fail_on={"read", "delete"})
    app.dependency_overrides[get_storage_adapter_dep] = lambda: flaky
    try:
        up = client.post(
            f"/api/v1/admin/products/{product_id}/images",
            files={"file": ("capa.png", png_bytes, "image/png")},
        )
        assert up.status_code == 201
        image_id = up.json()["id"]

        read_pub = client.get(f"/api/v1/products/{product_id}/images/{image_id}")
        assert read_pub.status_code == 503
        assert read_pub.json()["detail"]["code"] == "storage_unavailable"

        read_admin = client.get(f"/api/v1/admin/products/{product_id}/images/{image_id}")
        assert read_admin.status_code == 503
        assert read_admin.json()["detail"]["code"] == "storage_unavailable"

        # Libera read (para backup) e mantém falha apenas em delete -> 503 com rollback no banco
        flaky._fail_on = {"delete"}
        del_resp = client.delete(f"/api/v1/admin/products/{product_id}/images/{image_id}")
        assert del_resp.status_code == 503
        assert del_resp.json()["detail"]["code"] == "storage_unavailable"

        db.expire_all()
        assert db.get(ProductImage, uuid.UUID(image_id)) is not None
    finally:
        app.dependency_overrides.pop(get_storage_adapter_dep, None)


def test_catalog_public_base_url_override(
    client: TestClient,
    db: Session,
    tmp_storage: LocalStorageAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login_as_admin(client, db)
    prod = client.post("/api/v1/admin/products", json=BASE_PRODUCT).json()
    product_id = prod["id"]

    up = client.post(
        f"/api/v1/admin/products/{product_id}/images",
        files={"file": ("capa.png", _make_image_bytes("PNG"), "image/png")},
    )
    assert up.status_code == 201
    img_row = db.get(ProductImage, uuid.UUID(up.json()["id"]))
    assert img_row is not None

    monkeypatch.setattr(settings, "catalog_public_base_url", "https://cdn.loja.com.br/")
    pub = client.get(f"/api/v1/products/{prod['slug']}").json()
    assert (
        pub["images"][0]["url"]
        == f"https://cdn.loja.com.br/api/v1/products/{product_id}/images/{img_row.id}"
    )
    assert img_row.file_key not in pub["images"][0]["url"]


def test_delete_variant_soft_deactivates_instead_of_hard_delete(
    client: TestClient, db: Session
) -> None:
    _login_as_admin(client, db)
    prod = client.post(
        "/api/v1/admin/products",
        json={**BASE_PRODUCT, "variants": [BASE_VARIANT]},
    ).json()
    variant_id = prod["variants"][0]["id"]

    del_resp = client.delete(f"/api/v1/admin/variants/{variant_id}")
    assert del_resp.status_code == 204

    db.expire_all()
    variant_row = db.get(ProductVariant, uuid.UUID(variant_id))
    assert variant_row is not None
    assert variant_row.active is False

    # Oculta no catálogo público, preservada no admin
    pub = client.get(f"/api/v1/products/{prod['slug']}").json()
    assert pub["variants"] == []
    admin_detail = client.get(f"/api/v1/admin/products/{prod['id']}").json()
    assert len(admin_detail["variants"]) == 1
    assert admin_detail["variants"][0]["active"] is False


def test_create_product_duplicate_skus_in_payload_returns_409(
    client: TestClient, db: Session
) -> None:
    _login_as_admin(client, db)
    resp = client.post(
        "/api/v1/admin/products",
        json={
            **BASE_PRODUCT,
            "variants": [BASE_VARIANT, {**BASE_VARIANT, "price_cents": 15990}],
        },
    )
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "variant_sku_exists"


def test_slug_containing_sku_word_conflict_returns_product_slug_exists(
    client: TestClient, db: Session
) -> None:
    from sqlalchemy.exc import IntegrityError

    _login_as_admin(client, db)
    slug_with_sku = "almofada-sku-teste"
    first = client.post(
        "/api/v1/admin/products",
        json={**BASE_PRODUCT, "slug": slug_with_sku},
    )
    assert first.status_code == 201

    # Via endpoint (pré-checagem)
    dup = client.post(
        "/api/v1/admin/products",
        json={**BASE_PRODUCT, "slug": slug_with_sku},
    )
    assert dup.status_code == 409
    assert dup.json()["detail"]["code"] == "product_slug_exists"

    # Via IntegrityError real do PostgreSQL (simulando race condition)
    db.add(
        Product(
            slug=slug_with_sku,
            name="Duplicado Race",
            product_type=ProductType.ALMOFADA,
            print_mode=PrintMode.READY_MADE,
            description="Teste",
            production_days=0,
            active=True,
        )
    )
    with pytest.raises(IntegrityError) as exc_info:
        db.commit()
    db.rollback()

    http_exc = admin_product_service._handle_catalog_integrity_error(exc_info.value)
    assert http_exc.status_code == 409
    assert http_exc.detail["code"] == "product_slug_exists"


def test_upload_image_post_commit_failure_does_not_delete_saved_file(
    client: TestClient,
    db: Session,
    tmp_storage: LocalStorageAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login_as_admin(client, db)
    prod = client.post("/api/v1/admin/products", json=BASE_PRODUCT).json()
    product_id = prod["id"]

    original_refresh = Session.refresh

    def _boom_on_image_refresh(self: Session, instance: object, *args, **kwargs) -> None:
        if isinstance(instance, ProductImage):
            raise RuntimeError("simulated post-commit refresh failure")
        original_refresh(self, instance, *args, **kwargs)

    monkeypatch.setattr(Session, "refresh", _boom_on_image_refresh)

    with pytest.raises(RuntimeError, match="simulated post-commit refresh failure"):
        client.post(
            f"/api/v1/admin/products/{product_id}/images",
            files={"file": ("capa.png", _make_image_bytes("PNG"), "image/png")},
        )

    db.expire_all()
    image_row = db.scalar(
        select(ProductImage).where(ProductImage.product_id == uuid.UUID(product_id))
    )
    assert image_row is not None
    assert tmp_storage.exists(image_row.file_key)


def test_delete_image_commit_failure_preserves_file_in_storage(
    client: TestClient,
    db: Session,
    tmp_storage: LocalStorageAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login_as_admin(client, db)
    prod = client.post("/api/v1/admin/products", json=BASE_PRODUCT).json()
    product_id = prod["id"]

    png_bytes = _make_image_bytes("PNG")
    up = client.post(
        f"/api/v1/admin/products/{product_id}/images",
        files={"file": ("capa.png", png_bytes, "image/png")},
    )
    assert up.status_code == 201
    image_id = up.json()["id"]
    image_row = db.get(ProductImage, uuid.UUID(image_id))
    assert image_row is not None
    file_key = image_row.file_key
    assert tmp_storage.exists(file_key)
    stored_bytes = tmp_storage.read(file_key)

    def _fail_commit(self: Session) -> None:
        raise RuntimeError("simulated delete commit failure")

    monkeypatch.setattr(Session, "commit", _fail_commit)

    with pytest.raises(RuntimeError, match="simulated delete commit failure"):
        client.delete(f"/api/v1/admin/products/{product_id}/images/{image_id}")

    # Ação compensatória restaura os bytes exatos no storage e o banco permanece consistente
    assert tmp_storage.exists(file_key)
    assert tmp_storage.read(file_key) == stored_bytes
    db.expire_all()
    assert db.get(ProductImage, uuid.UUID(image_id)) is not None


def test_delete_image_commit_failure_skips_restore_when_deleted_concurrently(
    client: TestClient,
    db: Session,
    tmp_storage: LocalStorageAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.session import SessionLocal

    _login_as_admin(client, db)
    prod = client.post("/api/v1/admin/products", json=BASE_PRODUCT).json()
    product_id = prod["id"]

    png_bytes = _make_image_bytes("PNG")
    up = client.post(
        f"/api/v1/admin/products/{product_id}/images",
        files={"file": ("capa.png", png_bytes, "image/png")},
    )
    assert up.status_code == 201
    image_id = up.json()["id"]
    image_row = db.get(ProductImage, uuid.UUID(image_id))
    assert image_row is not None
    file_key = image_row.file_key
    assert tmp_storage.exists(file_key)

    save_calls: list[str] = []
    original_save = tmp_storage.save

    def _spy_save(key: str, data: bytes, content_type: str) -> str:
        save_calls.append(key)
        return original_save(key, data, content_type)

    monkeypatch.setattr(tmp_storage, "save", _spy_save)

    original_commit = Session.commit
    original_rollback = Session.rollback
    simulated_failure_triggered = False

    def _fail_delete_commit(self: Session) -> None:
        nonlocal simulated_failure_triggered
        if not simulated_failure_triggered:
            simulated_failure_triggered = True
            raise RuntimeError("simulated concurrent delete commit failure")
        original_commit(self)

    def _delete_concurrently_after_rollback(self: Session) -> None:
        original_rollback(self)
        # Simula outra transação removendo o registro logo após o rollback liberar o lock
        if simulated_failure_triggered:
            with SessionLocal() as concurrent_db:
                row = concurrent_db.get(ProductImage, uuid.UUID(image_id))
                if row is not None:
                    concurrent_db.delete(row)
                    original_commit(concurrent_db)

    monkeypatch.setattr(Session, "commit", _fail_delete_commit)
    monkeypatch.setattr(Session, "rollback", _delete_concurrently_after_rollback)

    with pytest.raises(RuntimeError, match="simulated concurrent delete commit failure"):
        client.delete(f"/api/v1/admin/products/{product_id}/images/{image_id}")

    # Registro já não existia ao readquirir o lock -> storage.save não deve ser chamado
    assert save_calls == []
    assert not tmp_storage.exists(file_key)
    db.expire_all()
    assert db.get(ProductImage, uuid.UUID(image_id)) is None


def test_upload_image_does_not_call_storage_save_when_variant_invalid_or_removed_before_lock(
    client: TestClient,
    db: Session,
    tmp_storage: LocalStorageAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.session import SessionLocal

    _login_as_admin(client, db)
    prod = client.post(
        "/api/v1/admin/products",
        json={**BASE_PRODUCT, "variants": [BASE_VARIANT]},
    ).json()
    product_id = prod["id"]
    variant_id = prod["variants"][0]["id"]
    upload_url = f"/api/v1/admin/products/{product_id}/images"
    png_bytes = _make_image_bytes("PNG")

    save_calls: list[str] = []
    original_save = tmp_storage.save

    def _spy_save(file_key: str, data: bytes, content_type: str) -> str:
        save_calls.append(file_key)
        return original_save(file_key, data, content_type)

    monkeypatch.setattr(tmp_storage, "save", _spy_save)

    # 1) variant_id inválido -> 404 variant_not_found sem chamar storage.save
    invalid_resp = client.post(
        upload_url,
        files={"file": ("capa.png", png_bytes, "image/png")},
        data={"variant_id": str(uuid.uuid4())},
    )
    assert invalid_resp.status_code == 404
    assert invalid_resp.json()["detail"]["code"] == "variant_not_found"
    assert save_calls == []

    # 2) variant_id existe no fast-fail, mas é removida concorrentemente antes do lock -> 404 sem chamar storage.save
    original_optimize = admin_product_service.optimize_catalog_image

    def _optimize_and_remove_variant(data, filename, content_type, *, max_side):
        optimized = original_optimize(data, filename, content_type, max_side=max_side)
        with SessionLocal() as concurrent_db:
            variant_row = concurrent_db.get(ProductVariant, uuid.UUID(variant_id))
            if variant_row is not None:
                concurrent_db.delete(variant_row)
                concurrent_db.commit()
        return optimized

    monkeypatch.setattr(
        admin_product_service,
        "optimize_catalog_image",
        _optimize_and_remove_variant,
    )

    race_resp = client.post(
        upload_url,
        files={"file": ("capa.png", png_bytes, "image/png")},
        data={"variant_id": variant_id},
    )
    assert race_resp.status_code == 404
    assert race_resp.json()["detail"]["code"] == "variant_not_found"
    assert save_calls == []
    assert [p for p in tmp_storage.base_dir.rglob("*") if p.is_file()] == []


def test_public_product_image_etag_revalidation_and_deactivation(
    client: TestClient,
    db: Session,
    tmp_storage: LocalStorageAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login_as_admin(client, db)
    prod = client.post(
        "/api/v1/admin/products",
        json={**BASE_PRODUCT, "variants": [BASE_VARIANT]},
    ).json()
    product_id = prod["id"]
    variant_id = prod["variants"][0]["id"]
    upload_url = f"/api/v1/admin/products/{product_id}/images"
    png_bytes = _make_image_bytes("PNG")

    general = client.post(
        upload_url,
        files={"file": ("geral.png", png_bytes, "image/png")},
    ).json()
    linked = client.post(
        upload_url,
        files={"file": ("variante.png", png_bytes, "image/png")},
        data={"variant_id": variant_id},
    ).json()

    general_url = f"/api/v1/products/{product_id}/images/{general['id']}"
    linked_url = f"/api/v1/products/{product_id}/images/{linked['id']}"

    read_calls: list[str] = []
    original_read = tmp_storage.read

    def _spy_read(file_key: str) -> bytes:
        read_calls.append(file_key)
        return original_read(file_key)

    monkeypatch.setattr(tmp_storage, "read", _spy_read)

    # 1) GET sem If-None-Match -> 200 com Cache-Control: public, no-cache e ETag
    resp_linked = client.get(linked_url)
    assert resp_linked.status_code == 200
    assert resp_linked.headers["content-type"] == "image/webp"
    assert resp_linked.headers["cache-control"] == "public, no-cache"
    assert resp_linked.headers["x-content-type-options"] == "nosniff"
    assert resp_linked.headers["content-disposition"] == "inline"
    linked_etag = resp_linked.headers["etag"]
    assert linked_etag == f'"{linked["id"]}"'
    assert len(read_calls) == 1

    # 2) GET com If-None-Match enquanto ativo -> 304 Not Modified sem ler storage
    not_modified = client.get(linked_url, headers={"If-None-Match": linked_etag})
    assert not_modified.status_code == 304
    assert not_modified.content == b""
    assert not_modified.headers["etag"] == linked_etag
    assert not_modified.headers["cache-control"] == "public, no-cache"
    assert len(read_calls) == 1

    # 3) Desativa a variante vinculada -> 404 mesmo enviando If-None-Match
    deact_var = client.patch(
        f"/api/v1/admin/products/{product_id}/variants/{variant_id}",
        json={"active": False},
    )
    assert deact_var.status_code == 200

    blocked_var = client.get(linked_url, headers={"If-None-Match": linked_etag})
    assert blocked_var.status_code == 404
    assert len(read_calls) == 1

    # Imagem geral ainda ativa responde 304 com If-None-Match
    general_etag = f'"{general["id"]}"'
    general_304 = client.get(general_url, headers={"If-None-Match": general_etag})
    assert general_304.status_code == 304
    assert general_304.headers["etag"] == general_etag
    assert general_304.headers["cache-control"] == "public, no-cache"

    # 4) Desativa o produto -> imagem geral também retorna 404 mesmo com If-None-Match
    deact_prod = client.patch(
        f"/api/v1/admin/products/{product_id}",
        json={"active": False},
    )
    assert deact_prod.status_code == 200

    blocked_prod = client.get(general_url, headers={"If-None-Match": general_etag})
    assert blocked_prod.status_code == 404
    assert len(read_calls) == 1
