from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
from threading import get_ident
import uuid

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import engine
from app.main import app
from app.models.collection import CollectionMedia
from app.models.user import User
from app.services.storage_service import (
    LocalStorageAdapter,
    StorageAdapter,
    StorageError,
    get_storage_adapter_dep,
)
from scripts.create_admin import create_admin_user

CUSTOMER_PAYLOAD = {
    "name": "Clara Cliente",
    "email": "clara.collections@example.com",
    "password": "CustomerPassword123!",
    "cpf_cnpj": "55566677788",
    "phone": "11977776666",
}

BASE_COLLECTION = {
    "name": "Coleção Verão Tropical",
    "slug": "verao-tropical",
    "description": "Estampas leves e vibrantes para salas ensolaradas.",
    "active": True,
    "featured_on_home": True,
    "home_position": 1,
    "home_headline": "Luz de Verão",
    "home_cta_label": "Explorar coleção",
    "home_layout": "full_bleed",
    "home_motion": "ken_burns",
    "home_text_tone": "light",
}

BASE_PRODUCT = {
    "slug": "almofada-botanica-45",
    "name": "Almofada Botânica 45x45",
    "product_type": "almofada",
    "print_mode": "ready_made",
    "description": "Almofada editorial de algodão.",
    "production_days": 2,
    "active": True,
}

BASE_VARIANT = {
    "sku": "ALM-BOT-45-ALG",
    "attributes": {"tamanho": "45x45", "tecido": "algodão"},
    "price_cents": 8990,
    "stock_qty": 10,
    "weight_grams": 450,
    "height_cm": 15,
    "width_cm": 45,
    "length_cm": 45,
    "active": True,
}


def _make_image_bytes(fmt: str = "PNG", size: tuple[int, int] = (32, 32)) -> bytes:
    buf = io.BytesIO()
    mode = "RGBA" if fmt in ("PNG", "WEBP") else "RGB"
    color = (60, 140, 190, 255) if mode == "RGBA" else (60, 140, 190)
    img = Image.new(mode, size, color)
    img.save(buf, format=fmt)
    return buf.getvalue()


def _login_as_admin(client: TestClient, db: Session) -> User:
    admin = create_admin_user(
        db,
        name="Admin Etapa7A",
        email="admin7a@catalogo.com",
        password="AdminPassword123!",
        cpf_cnpj="33444555000199",
        phone="11944443333",
    )
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "admin7a@catalogo.com", "password": "AdminPassword123!"},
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


class _SpyStorage(StorageAdapter):
    def __init__(self, inner: StorageAdapter) -> None:
        self.inner = inner
        self.save_calls: list[str] = []
        self.read_calls: list[str] = []
        self.delete_calls: list[str] = []

    def save(self, file_key: str, data: bytes, content_type: str) -> str:
        self.save_calls.append(file_key)
        return self.inner.save(file_key, data, content_type)

    def exists(self, file_key: str) -> bool:
        return self.inner.exists(file_key)

    def read(self, file_key: str) -> bytes:
        self.read_calls.append(file_key)
        return self.inner.read(file_key)

    def delete(self, file_key: str) -> None:
        self.delete_calls.append(file_key)
        self.inner.delete(file_key)


@pytest.fixture
def spy_storage(tmp_path: Path):
    adapter = _SpyStorage(LocalStorageAdapter(tmp_path))
    app.dependency_overrides[get_storage_adapter_dep] = lambda: adapter
    try:
        yield adapter
    finally:
        app.dependency_overrides.pop(get_storage_adapter_dep, None)


def test_rbac_all_admin_collection_endpoints(client: TestClient) -> None:
    cid = str(uuid.uuid4())
    mid = str(uuid.uuid4())
    png = _make_image_bytes("PNG")

    def _assert_status(expected: int) -> None:
        assert client.get("/api/v1/admin/collections").status_code == expected
        assert client.get(f"/api/v1/admin/collections/{cid}").status_code == expected
        assert (
            client.post("/api/v1/admin/collections", json=BASE_COLLECTION).status_code
            == expected
        )
        assert (
            client.patch(
                f"/api/v1/admin/collections/{cid}", json={"name": "Novo"}
            ).status_code
            == expected
        )
        assert client.delete(f"/api/v1/admin/collections/{cid}").status_code == expected
        assert (
            client.put(
                f"/api/v1/admin/collections/{cid}/products", json={"product_ids": []}
            ).status_code
            == expected
        )
        assert (
            client.post(
                f"/api/v1/admin/collections/{cid}/media",
                files={"file": ("hero.png", png, "image/png")},
            ).status_code
            == expected
        )
        assert (
            client.patch(
                f"/api/v1/admin/collections/{cid}/media/{mid}",
                json={"position": 1},
            ).status_code
            == expected
        )
        assert (
            client.delete(
                f"/api/v1/admin/collections/{cid}/media/{mid}"
            ).status_code
            == expected
        )
        assert (
            client.get(
                f"/api/v1/admin/collections/{cid}/media/{mid}"
            ).status_code
            == expected
        )

    _assert_status(401)
    _login_as_customer(client)
    _assert_status(403)


def test_admin_collection_crud_validations_and_partial_update(
    client: TestClient, db: Session
) -> None:
    _login_as_admin(client, db)

    # INT4 boundary and invalid enums
    assert (
        client.post(
            "/api/v1/admin/collections",
            json={**BASE_COLLECTION, "home_position": 2_147_483_648},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/admin/collections",
            json={**BASE_COLLECTION, "home_position": -1},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/admin/collections",
            json={**BASE_COLLECTION, "home_layout": "carousel"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/admin/collections",
            json={**BASE_COLLECTION, "home_motion": "bounce"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/admin/collections",
            json={**BASE_COLLECTION, "home_text_tone": "sepia"},
        ).status_code
        == 422
    )

    now = datetime.now(timezone.utc)
    # ends_at <= starts_at on create
    assert (
        client.post(
            "/api/v1/admin/collections",
            json={
                **BASE_COLLECTION,
                "starts_at": (now + timedelta(days=2)).isoformat(),
                "ends_at": (now + timedelta(days=1)).isoformat(),
            },
        ).status_code
        == 422
    )

    # Create valid collection with schedule
    starts = now - timedelta(hours=2)
    ends = now + timedelta(days=5)
    created_resp = client.post(
        "/api/v1/admin/collections",
        json={
            **BASE_COLLECTION,
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
        },
    )
    assert created_resp.status_code == 201
    created = created_resp.json()
    cid = created["id"]
    assert created["slug"] == "verao-tropical"
    assert created["products_count"] == 0
    assert created["media"] == []

    # Duplicate slug -> 409 collection_slug_exists
    dup = client.post("/api/v1/admin/collections", json=BASE_COLLECTION)
    assert dup.status_code == 409
    assert dup.json()["detail"]["code"] == "collection_slug_exists"

    # PartialUpdate: omit untouched fields, reject null on NOT NULL
    assert (
        client.patch(
            f"/api/v1/admin/collections/{cid}",
            json={"name": None},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/v1/admin/collections/{cid}",
            json={"home_layout": None},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/v1/admin/collections/{cid}",
            json={"home_position": 2_147_483_648},
        ).status_code
        == 422
    )

    # PATCH combining ends_at <= existing starts_at -> 422
    assert (
        client.patch(
            f"/api/v1/admin/collections/{cid}",
            json={"ends_at": (starts - timedelta(minutes=1)).isoformat()},
        ).status_code
        == 422
    )
    # PATCH combining starts_at >= existing ends_at -> 422
    assert (
        client.patch(
            f"/api/v1/admin/collections/{cid}",
            json={"starts_at": (ends + timedelta(minutes=1)).isoformat()},
        ).status_code
        == 422
    )

    # PATCH clearing nullable fields and updating INT4 max
    patched_resp = client.patch(
        f"/api/v1/admin/collections/{cid}",
        json={
            "description": None,
            "home_headline": None,
            "starts_at": None,
            "ends_at": None,
            "home_position": 2_147_483_647,
        },
    )
    assert patched_resp.status_code == 200
    patched = patched_resp.json()
    assert patched["name"] == BASE_COLLECTION["name"]
    assert patched["description"] is None
    assert patched["home_headline"] is None
    assert patched["starts_at"] is None
    assert patched["ends_at"] is None
    assert patched["home_position"] == 2_147_483_647

    # Create a second collection to test slug conflict on PATCH and list ordering
    c2_resp = client.post(
        "/api/v1/admin/collections",
        json={
            "name": "Coleção Outono",
            "slug": "outono-aconchego",
            "featured_on_home": True,
            "home_position": 0,
        },
    )
    assert c2_resp.status_code == 201
    c2_id = c2_resp.json()["id"]

    conflict_patch = client.patch(
        f"/api/v1/admin/collections/{c2_id}",
        json={"slug": "verao-tropical"},
    )
    assert conflict_patch.status_code == 409
    assert conflict_patch.json()["detail"]["code"] == "collection_slug_exists"

    # List ordering: featured_on_home DESC, home_position ASC, created_at DESC
    listed = client.get("/api/v1/admin/collections").json()
    assert [item["slug"] for item in listed] == ["outono-aconchego", "verao-tropical"]

    # Soft delete sets active=False and featured_on_home=False
    del_resp = client.delete(f"/api/v1/admin/collections/{c2_id}")
    assert del_resp.status_code == 204
    c2_detail = client.get(f"/api/v1/admin/collections/{c2_id}").json()
    assert c2_detail["active"] is False
    assert c2_detail["featured_on_home"] is False


def test_collection_products_curation_and_public_isolation(
    client: TestClient, db: Session, spy_storage: _SpyStorage
) -> None:
    _login_as_admin(client, db)

    # Create 3 products (one will be deactivated)
    p1 = client.post(
        "/api/v1/admin/products",
        json={
            **BASE_PRODUCT,
            "slug": "prod-alpha",
            "name": "Produto Alpha",
            "variants": [
                {**BASE_VARIANT, "sku": "SKU-ALPHA-ACTIVE", "active": True},
                {**BASE_VARIANT, "sku": "SKU-ALPHA-INACTIVE", "active": False},
            ],
        },
    ).json()
    p2 = client.post(
        "/api/v1/admin/products",
        json={
            **BASE_PRODUCT,
            "slug": "prod-beta",
            "name": "Produto Beta",
            "variants": [{**BASE_VARIANT, "sku": "SKU-BETA-ACTIVE", "active": True}],
        },
    ).json()
    p3 = client.post(
        "/api/v1/admin/products",
        json={
            **BASE_PRODUCT,
            "slug": "prod-gamma-inativo",
            "name": "Produto Gamma Inativo",
            "active": False,
            "variants": [{**BASE_VARIANT, "sku": "SKU-GAMMA-1", "active": True}],
        },
    ).json()

    active_variant_id = next(v["id"] for v in p1["variants"] if v["active"])
    inactive_variant_id = next(v["id"] for v in p1["variants"] if not v["active"])

    # Upload 3 images for p1: 1 general, 1 active variant, 1 inactive variant
    png = _make_image_bytes("PNG")
    img_general = client.post(
        f"/api/v1/admin/products/{p1['id']}/images",
        files={"file": ("general.png", png, "image/png")},
        data={"position": "0", "is_primary": "true"},
    ).json()
    img_active_var = client.post(
        f"/api/v1/admin/products/{p1['id']}/images",
        files={"file": ("active.png", png, "image/png")},
        data={"position": "1", "variant_id": active_variant_id},
    ).json()
    img_inactive_var = client.post(
        f"/api/v1/admin/products/{p1['id']}/images",
        files={"file": ("inactive.png", png, "image/png")},
        data={"position": "2", "variant_id": inactive_variant_id},
    ).json()

    col = client.post("/api/v1/admin/collections", json=BASE_COLLECTION).json()
    cid = col["id"]

    # Reject duplicate product_ids -> 422
    assert (
        client.put(
            f"/api/v1/admin/collections/{cid}/products",
            json={"product_ids": [p1["id"], p1["id"]]},
        ).status_code
        == 422
    )

    # Reject non-existent product -> 404 product_not_found
    missing_resp = client.put(
        f"/api/v1/admin/collections/{cid}/products",
        json={"product_ids": [p1["id"], str(uuid.uuid4())]},
    )
    assert missing_resp.status_code == 404
    assert missing_resp.json()["detail"]["code"] == "product_not_found"

    # Link products in explicit order: [p2, p3 (inactive), p1]
    put_resp = client.put(
        f"/api/v1/admin/collections/{cid}/products",
        json={"product_ids": [p2["id"], p3["id"], p1["id"]]},
    )
    assert put_resp.status_code == 200
    admin_detail = put_resp.json()
    assert admin_detail["products_count"] == 3
    assert [p["id"] for p in admin_detail["products"]] == [
        p2["id"],
        p3["id"],
        p1["id"],
    ]
    assert [p["position"] for p in admin_detail["products"]] == [0, 1, 2]
    assert admin_detail["products"][2]["primary_image_url"] == (
        f"/api/v1/admin/products/{p1['id']}/images/{img_general['id']}"
    )

    # Public collection endpoint: hides inactive product p3, preserves [p2, p1] order,
    # hides inactive variant and inactive-variant image on p1.
    pub_resp = client.get(f"/api/v1/collections/{col['slug']}")
    assert pub_resp.status_code == 200
    pub_data = pub_resp.json()
    assert [p["id"] for p in pub_data["products"]] == [p2["id"], p1["id"]]

    pub_p1 = pub_data["products"][1]
    assert [v["id"] for v in pub_p1["variants"]] == [active_variant_id]
    pub_p1_img_ids = [img["id"] for img in pub_p1["images"]]
    assert img_general["id"] in pub_p1_img_ids
    assert img_active_var["id"] in pub_p1_img_ids
    assert img_inactive_var["id"] not in pub_p1_img_ids


def test_collection_media_upload_limit_lock_and_cleanup(
    client: TestClient,
    db: Session,
    spy_storage: _SpyStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login_as_admin(client, db)
    png = _make_image_bytes("PNG")
    jpg = _make_image_bytes("JPEG")
    webp = _make_image_bytes("WEBP")

    # 1) Non-existent collection -> 404, storage.save MUST NOT be called
    missing = client.post(
        f"/api/v1/admin/collections/{uuid.uuid4()}/media",
        files={"file": ("hero.png", png, "image/png")},
    )
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "collection_not_found"
    assert spy_storage.save_calls == []

    col = client.post("/api/v1/admin/collections", json=BASE_COLLECTION).json()
    cid = col["id"]

    # 2) Upload 4 valid media items (limit = 4)
    uploaded_ids: list[str] = []
    for idx, (fname, payload, mime) in enumerate(
        [
            ("a.png", png, "image/png"),
            ("b.jpg", jpg, "image/jpeg"),
            ("c.webp", webp, "image/webp"),
            ("d.png", png, "image/png"),
        ]
    ):
        resp = client.post(
            f"/api/v1/admin/collections/{cid}/media",
            files={"file": (fname, payload, mime)},
            data={"alt_text": f"Foto {idx}", "position": str(idx)},
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["url"] == f"/api/v1/admin/collections/{cid}/media/{body['id']}"
        uploaded_ids.append(body["id"])

    assert len(spy_storage.save_calls) == 4
    assert all(key.startswith(f"collections/{cid}/") for key in spy_storage.save_calls)

    # 3) 5th upload -> 409 collection_media_limit_reached, storage.save MUST NOT be called
    fifth = client.post(
        f"/api/v1/admin/collections/{cid}/media",
        files={"file": ("e.png", png, "image/png")},
    )
    assert fifth.status_code == 409
    assert fifth.json()["detail"]["code"] == "collection_media_limit_reached"
    assert len(spy_storage.save_calls) == 4

    # 4) Admin preview headers
    preview = client.get(f"/api/v1/admin/collections/{cid}/media/{uploaded_ids[0]}")
    assert preview.status_code == 200
    assert preview.headers["cache-control"] == "no-store"
    assert preview.headers["x-content-type-options"] == "nosniff"
    assert preview.headers["content-disposition"] == "inline"
    with Image.open(io.BytesIO(preview.content)) as image:
        assert image.format == "WEBP"

    # 5) PATCH media alt_text & position
    patch_media = client.patch(
        f"/api/v1/admin/collections/{cid}/media/{uploaded_ids[0]}",
        json={"alt_text": "Capa atualizada", "position": 10},
    )
    assert patch_media.status_code == 200
    assert patch_media.json()["alt_text"] == "Capa atualizada"
    assert patch_media.json()["position"] == 10

    # 6) DELETE media removes DB row and deletes from storage
    del_media = client.delete(
        f"/api/v1/admin/collections/{cid}/media/{uploaded_ids[3]}"
    )
    assert del_media.status_code == 204
    assert len(spy_storage.delete_calls) == 1
    assert not spy_storage.exists(spy_storage.delete_calls[0])

    # 7) Best-effort cleanup if DB commit fails after storage.save()
    original_commit = Session.commit

    def _failing_commit(self: Session) -> None:
        if any(isinstance(obj, CollectionMedia) for obj in self.new):
            raise RuntimeError("simulated DB commit failure")
        return original_commit(self)

    monkeypatch.setattr(Session, "commit", _failing_commit)
    with pytest.raises(RuntimeError, match="simulated DB commit failure"):
        client.post(
            f"/api/v1/admin/collections/{cid}/media",
            files={"file": ("rollback.png", png, "image/png")},
        )

    assert len(spy_storage.save_calls) == 5
    orphaned_key = spy_storage.save_calls[-1]
    assert orphaned_key in spy_storage.delete_calls
    assert not spy_storage.exists(orphaned_key)


@pytest.mark.parametrize("failure", ["storage", "commit"])
def test_collection_media_delete_is_retryable_after_failure(
    client: TestClient,
    db: Session,
    spy_storage: _SpyStorage,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    _login_as_admin(client, db)
    collection = client.post("/api/v1/admin/collections", json=BASE_COLLECTION)
    assert collection.status_code == 201
    collection_id = collection.json()["id"]
    path = f"/api/v1/admin/collections/{collection_id}/media"
    uploaded = client.post(path, files={"file": ("banner.png", _make_image_bytes(), "image/png")})
    assert uploaded.status_code == 201
    media_id = uuid.UUID(uploaded.json()["id"])
    key = spy_storage.save_calls[-1]
    original = spy_storage.read(key)
    delete_url = f"{path}/{media_id}"

    assert client.portal is not None
    event_loop_thread = client.portal.call(get_ident)

    def unavailable_delete(file_key: str) -> None:
        assert get_ident() != event_loop_thread
        assert file_key == key
        raise StorageError("simulated origin timeout")

    def unavailable_commit(self: Session) -> None:
        raise RuntimeError("simulated database commit failure")

    with monkeypatch.context() as patch:
        if failure == "storage":
            patch.setattr(spy_storage, "delete", unavailable_delete)
            response = client.delete(delete_url)
            assert response.status_code == 503
            assert response.json()["detail"]["code"] == "storage_delete_failed"
            assert "simulated origin timeout" not in response.text
            assert "Failed to delete collection media" in caplog.text
        else:
            patch.setattr(Session, "commit", unavailable_commit)
            with pytest.raises(RuntimeError, match="simulated database commit failure"):
                client.delete(delete_url)
            assert spy_storage.delete_calls == [key]
            assert spy_storage.save_calls == [key, key]

    assert db.get(CollectionMedia, media_id) is not None
    assert spy_storage.read(key) == original

    assert client.delete(delete_url).status_code == 204
    db.expire_all()
    assert db.get(CollectionMedia, media_id) is None
    assert not spy_storage.exists(key)


def test_legacy_collection_png_remains_readable_and_deletable(
    client: TestClient,
    db: Session,
    spy_storage: _SpyStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login_as_admin(client, db)
    collection = client.post("/api/v1/admin/collections", json=BASE_COLLECTION).json()
    collection_id = uuid.UUID(collection["id"])
    key = f"collections/{collection_id}/legacy.png"
    png = _make_image_bytes("PNG")
    spy_storage.save(key, png, "image/png")
    media = CollectionMedia(collection_id=collection_id, file_key=key, mime_type="image/png")
    db.add(media)
    db.commit()

    path = f"/api/v1/collections/{collection_id}/media/{media.id}"
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == png

    monkeypatch.setattr(settings, "storage_backend", "r2")
    monkeypatch.setattr(settings, "r2_public_base_url", "https://images.example.com")
    public = client.get(f"/api/v1/collections/{collection['slug']}").json()
    assert public["media"][0]["url"] == f"https://images.example.com/{key}"
    redirect = client.get(path, follow_redirects=False)
    assert redirect.status_code == 307
    assert redirect.headers["location"] == public["media"][0]["url"]
    assert redirect.content == b""
    assert client.delete(path.replace("/v1/", "/v1/admin/")).status_code == 204
    assert not spy_storage.exists(key)


def test_public_home_visibility_cache_etag_and_base_url(
    client: TestClient,
    db: Session,
    spy_storage: _SpyStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login_as_admin(client, db)
    now = datetime.now(timezone.utc)
    png = _make_image_bytes("PNG")

    def _create_with_optional_media(payload: dict, *, with_media: bool = True) -> dict:
        col = client.post("/api/v1/admin/collections", json=payload).json()
        media = None
        if with_media:
            media = client.post(
                f"/api/v1/admin/collections/{col['id']}/media",
                files={"file": ("cover.png", png, "image/png")},
                data={"alt_text": "Capa", "position": "0"},
            ).json()
        return {"collection": col, "media": media}

    # Visible featured collections (positions 2 and 1)
    vis_pos2 = _create_with_optional_media(
        {
            **BASE_COLLECTION,
            "name": "Visível Pos 2",
            "slug": "visivel-pos-2",
            "home_position": 2,
            "starts_at": (now - timedelta(hours=1)).isoformat(),
            "ends_at": (now + timedelta(hours=2)).isoformat(),
        }
    )
    vis_pos1 = _create_with_optional_media(
        {
            **BASE_COLLECTION,
            "name": "Visível Pos 1",
            "slug": "visivel-pos-1",
            "home_position": 1,
        }
    )

    # Hidden from home for various reasons
    _create_with_optional_media(
        {
            **BASE_COLLECTION,
            "name": "Sem Mídia",
            "slug": "sem-midia",
            "home_position": 0,
        },
        with_media=False,
    )
    inactive_col = _create_with_optional_media(
        {
            **BASE_COLLECTION,
            "name": "Inativa",
            "slug": "inativa",
            "active": False,
        }
    )
    future_col = _create_with_optional_media(
        {
            **BASE_COLLECTION,
            "name": "Futura",
            "slug": "futura",
            "starts_at": (now + timedelta(hours=2)).isoformat(),
        }
    )
    expired_col = _create_with_optional_media(
        {
            **BASE_COLLECTION,
            "name": "Expirada",
            "slug": "expirada",
            "starts_at": (now - timedelta(days=2)).isoformat(),
            "ends_at": (now - timedelta(minutes=5)).isoformat(),
        }
    )
    _create_with_optional_media(
        {
            **BASE_COLLECTION,
            "name": "Não Destaque",
            "slug": "nao-destaque",
            "featured_on_home": False,
        }
    )

    # Logout to verify public access works anonymously
    client.post("/api/v1/auth/logout")

    # 1) GET /api/v1/home/collections returns only visible + featured + has media, ordered by home_position ASC
    home_resp = client.get("/api/v1/home/collections")
    assert home_resp.status_code == 200
    home_items = home_resp.json()
    assert [item["slug"] for item in home_items] == ["visivel-pos-1", "visivel-pos-2"]

    # 2) CATALOG_PUBLIC_BASE_URL prefixes endpoint path and NEVER exposes file_key directly
    monkeypatch.setattr(
        settings, "catalog_public_base_url", "https://cdn.almofadas.com.br/"
    )
    home_cdn = client.get("/api/v1/home/collections").json()
    media_url = home_cdn[0]["media"][0]["url"]
    c1_id = vis_pos1["collection"]["id"]
    m1_id = vis_pos1["media"]["id"]
    assert media_url == (
        f"https://cdn.almofadas.com.br/api/v1/collections/{c1_id}/media/{m1_id}"
    )
    saved_c1_key = next(
        k for k in spy_storage.save_calls if k.startswith(f"collections/{c1_id}/")
    )
    assert ".png" not in media_url
    assert saved_c1_key not in media_url
    monkeypatch.setattr(settings, "catalog_public_base_url", "")

    # 3) Inactive, future, expired return 404 on /api/v1/collections/{slug}
    for hidden in (inactive_col, future_col, expired_col):
        assert (
            client.get(f"/api/v1/collections/{hidden['collection']['slug']}").status_code
            == 404
        )

    # 4) Public media endpoint: headers, ETag, 304 without storage.read()
    spy_storage.read_calls.clear()
    media_path = f"/api/v1/collections/{c1_id}/media/{m1_id}"
    first_get = client.get(media_path)
    assert first_get.status_code == 200
    assert first_get.headers["cache-control"] == "public, no-cache"
    assert first_get.headers["etag"] == f'"{m1_id}"'
    assert first_get.headers["x-content-type-options"] == "nosniff"
    assert first_get.headers["content-disposition"] == "inline"
    assert first_get.headers["content-type"] == "image/webp"
    assert len(spy_storage.read_calls) == 1

    not_modified = client.get(media_path, headers={"If-None-Match": f'"{m1_id}"'})
    assert not_modified.status_code == 304
    assert not_modified.headers["cache-control"] == "public, no-cache"
    assert not_modified.headers["etag"] == f'"{m1_id}"'
    assert len(spy_storage.read_calls) == 1  # storage.read NOT called on 304

    # 5) Public media returns 404 (even with matching If-None-Match) for inactive/future/expired
    for hidden in (inactive_col, future_col, expired_col):
        h_cid = hidden["collection"]["id"]
        h_mid = hidden["media"]["id"]
        resp_hidden = client.get(
            f"/api/v1/collections/{h_cid}/media/{h_mid}",
            headers={"If-None-Match": f'"{h_mid}"'},
        )
        assert resp_hidden.status_code == 404

    # 6) Deactivating vis_pos1 immediately turns cached If-None-Match into 404
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "admin7a@catalogo.com", "password": "AdminPassword123!"},
        ).status_code
        == 200
    )
    assert client.delete(f"/api/v1/admin/collections/{c1_id}").status_code == 204
    client.post("/api/v1/auth/logout")
    after_deactivate = client.get(
        media_path, headers={"If-None-Match": f'"{m1_id}"'}
    )
    assert after_deactivate.status_code == 404

    # 7) Expiring vis_pos2 also turns cached If-None-Match into 404
    c2_id = vis_pos2["collection"]["id"]
    m2_id = vis_pos2["media"]["id"]
    c2_media_path = f"/api/v1/collections/{c2_id}/media/{m2_id}"
    assert (
        client.get(c2_media_path, headers={"If-None-Match": f'"{m2_id}"'}).status_code
        == 304
    )
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "admin7a@catalogo.com", "password": "AdminPassword123!"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/admin/collections/{c2_id}",
            json={"ends_at": (now - timedelta(seconds=1)).isoformat()},
        ).status_code
        == 200
    )
    client.post("/api/v1/auth/logout")
    assert (
        client.get(c2_media_path, headers={"If-None-Match": f'"{m2_id}"'}).status_code
        == 404
    )


def test_collection_media_upload_cleans_up_partial_file_on_save_error(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    _login_as_admin(client, db)
    col = client.post("/api/v1/admin/collections", json=BASE_COLLECTION).json()
    cid = col["id"]

    class _PartialWriteFailingStorage(StorageAdapter):
        def __init__(self, root: Path) -> None:
            self.inner = LocalStorageAdapter(root)
            self.attempted_keys: list[str] = []
            self.deleted_keys: list[str] = []

        def save(self, file_key: str, data: bytes, content_type: str) -> str:
            self.attempted_keys.append(file_key)
            # Simula escrita parcial antes da falha no storage
            self.inner.save(file_key, data[:16], content_type)
            raise StorageError("simulated partial write failure")

        def exists(self, file_key: str) -> bool:
            return self.inner.exists(file_key)

        def read(self, file_key: str) -> bytes:
            return self.inner.read(file_key)

        def delete(self, file_key: str) -> None:
            self.deleted_keys.append(file_key)
            self.inner.delete(file_key)

    failing_storage = _PartialWriteFailingStorage(tmp_path)
    app.dependency_overrides[get_storage_adapter_dep] = lambda: failing_storage
    try:
        resp = client.post(
            f"/api/v1/admin/collections/{cid}/media",
            files={"file": ("partial.png", _make_image_bytes("PNG"), "image/png")},
        )
    finally:
        app.dependency_overrides.pop(get_storage_adapter_dep, None)

    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "storage_unavailable"
    assert len(failing_storage.attempted_keys) == 1
    partial_key = failing_storage.attempted_keys[0]
    assert partial_key in failing_storage.deleted_keys
    assert not failing_storage.exists(partial_key)


def test_replace_collection_products_locks_for_key_share_and_handles_fk_race(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login_as_admin(client, db)
    p1 = client.post(
        "/api/v1/admin/products",
        json={**BASE_PRODUCT, "slug": "prod-lock-1", "name": "Prod Lock 1"},
    ).json()
    p2 = client.post(
        "/api/v1/admin/products",
        json={**BASE_PRODUCT, "slug": "prod-lock-2", "name": "Prod Lock 2"},
    ).json()
    col = client.post("/api/v1/admin/collections", json=BASE_COLLECTION).json()
    cid = col["id"]

    executed_sql: list[str] = []

    def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        executed_sql.append(statement)

    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        resp = client.put(
            f"/api/v1/admin/collections/{cid}/products",
            json={"product_ids": [p2["id"], p1["id"]]},
        )
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    assert resp.status_code == 200
    assert any(
        "FROM products" in sql and "FOR KEY SHARE" in sql.upper()
        for sql in executed_sql
    )

    # Simula violação de FK (pgcode 23503) em race de exclusão concorrente de produto
    class _FakeFkOrig(Exception):
        pgcode = "23503"

    original_commit = Session.commit

    def _fk_failing_commit(self: Session) -> None:
        if any(obj.__class__.__name__ == "CollectionProduct" for obj in self.new):
            raise IntegrityError("INSERT INTO collection_products", {}, _FakeFkOrig())
        return original_commit(self)

    monkeypatch.setattr(Session, "commit", _fk_failing_commit)
    race_resp = client.put(
        f"/api/v1/admin/collections/{cid}/products",
        json={"product_ids": [p1["id"]]},
    )
    assert race_resp.status_code == 404
    assert race_resp.json()["detail"]["code"] == "product_not_found"


def test_public_home_collections_uses_single_snapshot_query_without_empty_media(
    client: TestClient, db: Session, spy_storage: _SpyStorage
) -> None:
    _login_as_admin(client, db)
    png = _make_image_bytes("PNG")

    c_with_media = client.post(
        "/api/v1/admin/collections",
        json={
            **BASE_COLLECTION,
            "name": "Com Mídia",
            "slug": "com-midia-snapshot",
            "home_position": 1,
        },
    ).json()
    client.post(
        f"/api/v1/admin/collections/{c_with_media['id']}/media",
        files={"file": ("second.png", png, "image/png")},
        data={"alt_text": "Segunda", "position": "2"},
    )
    client.post(
        f"/api/v1/admin/collections/{c_with_media['id']}/media",
        files={"file": ("first.png", png, "image/png")},
        data={"alt_text": "Primeira", "position": "1"},
    )

    # Coleção em destaque sem mídia não deve aparecer
    client.post(
        "/api/v1/admin/collections",
        json={
            **BASE_COLLECTION,
            "name": "Sem Mídia",
            "slug": "sem-midia-snapshot",
            "home_position": 0,
        },
    )

    client.post("/api/v1/auth/logout")

    executed_sql: list[str] = []

    def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        executed_sql.append(statement)

    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        resp = client.get("/api/v1/home/collections")
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    assert items[0]["slug"] == "com-midia-snapshot"
    assert [m["alt_text"] for m in items[0]["media"]] == ["Primeira", "Segunda"]
    assert all(len(item["media"]) > 0 for item in items)

    select_queries = [
        sql for sql in executed_sql if sql.lstrip().upper().startswith("SELECT")
    ]
    assert len(select_queries) == 1
    assert "JOIN collection_media" in select_queries[0]


@pytest.mark.parametrize(
    "extreme_dt",
    [
        "0001-01-01T00:00:00+01:00",
        "9999-12-31T23:59:59-01:00",
    ],
)
def test_collection_extreme_offset_datetimes_return_422_instead_of_500(
    client: TestClient, db: Session, extreme_dt: str
) -> None:
    _login_as_admin(client, db)

    assert (
        client.post(
            "/api/v1/admin/collections",
            json={**BASE_COLLECTION, "slug": "dt-start-test", "starts_at": extreme_dt},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/admin/collections",
            json={**BASE_COLLECTION, "slug": "dt-end-test", "ends_at": extreme_dt},
        ).status_code
        == 422
    )

    col = client.post(
        "/api/v1/admin/collections",
        json={**BASE_COLLECTION, "slug": "dt-patch-base"},
    ).json()
    cid = col["id"]

    assert (
        client.patch(
            f"/api/v1/admin/collections/{cid}",
            json={"starts_at": extreme_dt},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/v1/admin/collections/{cid}",
            json={"ends_at": extreme_dt},
        ).status_code
        == 422
    )
