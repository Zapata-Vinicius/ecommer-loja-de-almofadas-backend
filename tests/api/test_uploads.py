from collections.abc import Generator
import io
from pathlib import Path
import uuid

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy.orm import Session

from app.main import app
from app.models.product import PrintMode, Product, ProductType
from app.services.storage.local import LocalStorageAdapter
from app.services.storage_service import get_storage_adapter_dep
from scripts.create_admin import create_admin_user

CUSTOMER_DATA = {
    "name": "Ana Cliente",
    "email": "ana.upload@example.com",
    "password": "CustomerPassword123!",
    "cpf_cnpj": "12345678901",
    "phone": "11999991111",
}


def _make_image_bytes(fmt: str, size: tuple[int, int] = (32, 32)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=(107, 79, 63))
    img.save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
def local_storage_dir(tmp_path: Path) -> Generator[Path, None, None]:
    storage_dir = tmp_path / "uploads_root"
    storage_dir.mkdir()
    adapter = LocalStorageAdapter(storage_dir)
    app.dependency_overrides[get_storage_adapter_dep] = lambda: adapter
    try:
        yield storage_dir
    finally:
        app.dependency_overrides.pop(get_storage_adapter_dep, None)


def _create_product(
    db: Session,
    *,
    slug: str,
    print_mode: PrintMode = PrintMode.CUSTOM,
    active: bool = True,
) -> Product:
    product = Product(
        slug=slug,
        name=f"Produto {slug}",
        product_type=ProductType.ALMOFADA,
        print_mode=print_mode,
        description="Almofada para teste de upload.",
        production_days=3,
        active=active,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def _login_customer(client: TestClient) -> dict:
    reg = client.post("/api/v1/auth/register", json=CUSTOMER_DATA)
    assert reg.status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": CUSTOMER_DATA["email"],
            "password": CUSTOMER_DATA["password"],
        },
    )
    assert login.status_code == 200
    return login.json()


def _login_admin(client: TestClient, db: Session) -> None:
    create_admin_user(
        db,
        name="Admin Upload",
        email="admin.upload@example.com",
        password="AdminPassword123!",
        cpf_cnpj="12345678000199",
        phone="11988887777",
    )
    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin.upload@example.com",
            "password": "AdminPassword123!",
        },
    )
    assert login.status_code == 200


@pytest.mark.parametrize(
    ("pil_format", "filename", "expected_ct", "expected_ext"),
    [
        ("PNG", "minha-arte-original.png", "image/png", ".png"),
        ("JPEG", "foto.jpg", "image/jpeg", ".jpg"),
        ("JPEG", "foto.jpeg", "image/jpeg", ".jpg"),
        ("WEBP", "estampa.webp", "image/webp", ".webp"),
    ],
)
def test_upload_valid_images_by_customer(
    client: TestClient,
    db: Session,
    local_storage_dir: Path,
    pil_format: str,
    filename: str,
    expected_ct: str,
    expected_ext: str,
) -> None:
    user = _login_customer(client)
    product = _create_product(db, slug=f"custom-{pil_format.lower()}-{filename}")
    raw = _make_image_bytes(pil_format)

    resp = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": (filename, raw, expected_ct)},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()

    assert set(body.keys()) == {"file_key", "content_type", "size_bytes"}
    assert body["content_type"] == expected_ct
    assert body["size_bytes"] == len(raw)
    assert body["file_key"].startswith(f"uploads/prints/{user['id']}/")
    assert body["file_key"].endswith(expected_ext)
    # Sem URL pública e sem nome original do arquivo na resposta
    assert "http://" not in body["file_key"]
    assert "https://" not in body["file_key"]
    assert Path(filename).stem not in body["file_key"]

    saved_file = local_storage_dir / body["file_key"]
    assert saved_file.is_file()
    assert saved_file.read_bytes() == raw


def test_upload_accepts_product_with_print_mode_both(
    client: TestClient, db: Session, local_storage_dir: Path
) -> None:
    _login_customer(client)
    product = _create_product(db, slug="almofada-both", print_mode=PrintMode.BOTH)
    raw = _make_image_bytes("PNG")

    resp = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("arte.png", raw, "image/png")},
    )
    assert resp.status_code == 201
    assert (local_storage_dir / resp.json()["file_key"]).is_file()


def test_upload_rejects_file_larger_than_10_mib(
    client: TestClient, db: Session, local_storage_dir: Path
) -> None:
    _login_customer(client)
    product = _create_product(db, slug="almofada-grande")
    oversized = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (10 * 1024 * 1024))

    resp = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("grande.png", oversized, "image/png")},
    )
    assert resp.status_code == 413
    assert list(local_storage_dir.rglob("*")) == []


def test_upload_rejects_disguised_text_and_executable_and_mismatched_extension(
    client: TestClient, db: Session, local_storage_dir: Path
) -> None:
    _login_customer(client)
    product = _create_product(db, slug="almofada-validacao")

    # Texto renomeado para .png
    resp_txt = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("fake.png", b"hello world not a png", "image/png")},
    )
    assert resp_txt.status_code == 415

    # Executável Windows (MZ header) renomeado para .png
    resp_exe = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("malware.png", b"MZ\x90\x00\x03\x00\x00\x00", "image/png")},
    )
    assert resp_exe.status_code == 415

    # JPEG real enviado com extensão .png (divergência magic bytes vs extensão)
    jpeg_bytes = _make_image_bytes("JPEG")
    resp_mismatch = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("trocado.png", jpeg_bytes, "image/png")},
    )
    assert resp_mismatch.status_code == 415

    # PNG com magic bytes corretos mas conteúdo corrompido (rejeitado pelo Pillow)
    resp_corrupt = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("corrompido.png", b"\x89PNG\r\n\x1a\ncorrupted", "image/png")},
    )
    assert resp_corrupt.status_code == 415

    # Nenhum arquivo foi gravado
    assert list(local_storage_dir.rglob("*")) == []


def test_upload_requires_authenticated_customer_rbac(
    client: TestClient, db: Session, local_storage_dir: Path
) -> None:
    product = _create_product(db, slug="almofada-rbac")
    raw = _make_image_bytes("PNG")

    # Sem autenticação -> 401
    unauth = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("arte.png", raw, "image/png")},
    )
    assert unauth.status_code == 401

    # Usuário admin -> 403
    _login_admin(client, db)
    admin_resp = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("arte.png", raw, "image/png")},
    )
    assert admin_resp.status_code == 403
    assert list(local_storage_dir.rglob("*")) == []


def test_upload_validates_product_existence_status_and_print_mode(
    client: TestClient, db: Session, local_storage_dir: Path
) -> None:
    _login_customer(client)
    raw = _make_image_bytes("PNG")

    # product_id inexistente -> 404
    not_found = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(uuid.uuid4())},
        files={"file": ("arte.png", raw, "image/png")},
    )
    assert not_found.status_code == 404

    # Produto inativo -> 404
    inactive = _create_product(db, slug="almofada-inativa", active=False)
    inactive_resp = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(inactive.id)},
        files={"file": ("arte.png", raw, "image/png")},
    )
    assert inactive_resp.status_code == 404

    # Produto ready_made (não permite personalização) -> 422
    ready_only = _create_product(
        db, slug="almofada-pronta", print_mode=PrintMode.READY_MADE
    )
    ready_resp = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(ready_only.id)},
        files={"file": ("arte.png", raw, "image/png")},
    )
    assert ready_resp.status_code == 422
    assert list(local_storage_dir.rglob("*")) == []


def test_upload_ignores_path_traversal_filename(
    client: TestClient, db: Session, local_storage_dir: Path
) -> None:
    user = _login_customer(client)
    product = _create_product(db, slug="almofada-traversal")
    raw = _make_image_bytes("PNG")

    resp = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("../../evil.png", raw, "image/png")},
    )
    assert resp.status_code == 201
    file_key = resp.json()["file_key"]
    assert ".." not in file_key
    assert "evil" not in file_key
    assert file_key.startswith(f"uploads/prints/{user['id']}/")

    saved_path = (local_storage_dir / file_key).resolve()
    assert saved_path.is_relative_to(local_storage_dir.resolve())
    assert saved_path.is_file()
    # Garante que nada escapou para o diretório pai
    assert not (local_storage_dir.parent / "evil.png").exists()


def test_middleware_rejects_declared_content_length_before_multipart_parser(
    client: TestClient, local_storage_dir: Path
) -> None:
    """Content-Length above UPLOAD_MAX_SIZE_BYTES + 256 KiB fails with 413 at ASGI layer
    before auth or multipart parsing even runs.
    """
    too_large = str((10 * 1024 * 1024) + 262_144 + 1)
    resp = client.post(
        "/api/v1/uploads/prints",
        content=b"tiny",
        headers={
            "Content-Type": "multipart/form-data; boundary=----test",
            "Content-Length": too_large,
        },
    )
    assert resp.status_code == 413
    assert list(local_storage_dir.rglob("*")) == []


def test_middleware_rejects_streaming_body_above_cap_without_content_length(
    client: TestClient, db: Session, local_storage_dir: Path
) -> None:
    """Even without a Content-Length header, streaming more than 10 MiB + 256 KiB
    is aborted in receive() with 413 before multipart parsing completes.
    """
    _login_customer(client)
    product = _create_product(db, slug="almofada-stream-cap")

    def oversized_stream():
        boundary = b"----streamcap"
        yield (
            b"--" + boundary + b"\r\n"
            b'Content-Disposition: form-data; name="product_id"\r\n\r\n'
            + str(product.id).encode("ascii")
            + b"\r\n--" + boundary + b"\r\n"
            b'Content-Disposition: form-data; name="file"; filename="big.png"\r\n'
            b"Content-Type: image/png\r\n\r\n"
        )
        chunk = b"\x00" * (256 * 1024)
        for _ in range(43):  # ~10.75 MiB > 10 MiB + 256 KiB
            yield chunk
        yield b"\r\n--" + boundary + b"--\r\n"

    resp = client.post(
        "/api/v1/uploads/prints",
        content=oversized_stream(),
        headers={"Content-Type": "multipart/form-data; boundary=----streamcap"},
    )
    assert resp.status_code == 413
    assert list(local_storage_dir.rglob("*")) == []


def test_upload_rejects_image_exceeding_pixel_limit_and_decompression_bomb_warning(
    client: TestClient,
    db: Session,
    local_storage_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _login_customer(client)
    product = _create_product(db, slug="almofada-pixel-bomb")

    # 1. Imagem válida pequena em bytes (~50 KB), mas com 49 MP (> 40 MP) -> 415
    big_dim_png = _make_image_bytes("PNG", size=(7000, 7000))
    resp_pixels = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("7000x7000.png", big_dim_png, "image/png")},
    )
    assert resp_pixels.status_code == 415
    assert list(local_storage_dir.rglob("*")) == []

    # 2. Imagem que dispara Image.DecompressionBombWarning do Pillow -> tratada como erro 415
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    bomb_png = _make_image_bytes("PNG", size=(40, 40))  # 1600 > 1000 -> warning
    resp_warning = client.post(
        "/api/v1/uploads/prints",
        data={"product_id": str(product.id)},
        files={"file": ("bomb.png", bomb_png, "image/png")},
    )
    assert resp_warning.status_code == 415
    assert list(local_storage_dir.rglob("*")) == []
