from pathlib import Path
import sys
from types import ModuleType

import pytest

from app.services.storage.base import (
    StorageError,
    StorageObjectNotFoundError,
    StoragePathError,
)
from app.services.storage.local import LocalStorageAdapter
from app.services.storage.r2 import R2StorageAdapter


def test_local_storage_save_read_exists_delete(tmp_path: Path) -> None:
    storage = LocalStorageAdapter(tmp_path)
    key = "uploads/prints/user-123/sample.png"
    payload = b"\x89PNG\r\n\x1a\nfake-bytes"

    saved_key = storage.save(key, payload, "image/png")
    assert saved_key == key
    assert storage.exists(key) is True
    assert storage.read(key) == payload

    resolved = storage.resolve_path(key)
    assert resolved.is_relative_to(tmp_path.resolve())
    assert resolved.is_file()

    storage.delete(key)
    assert storage.exists(key) is False


@pytest.mark.parametrize(
    "unsafe_key",
    [
        "../evil.png",
        "../../evil.png",
        "uploads/../../evil.png",
        "uploads/prints/../../../outside.png",
        "/etc/passwd",
        "\\windows\\system32\\evil.png",
        "uploads\\..\\evil.png",
        "C:/evil.png",
        "uploads/prints/null\x00byte.png",
        "",
        ".",
        "..",
    ],
)
def test_local_storage_blocks_path_traversal(tmp_path: Path, unsafe_key: str) -> None:
    root = tmp_path / "storage_root"
    root.mkdir()
    storage = LocalStorageAdapter(root)

    with pytest.raises(StoragePathError):
        storage.save(unsafe_key, b"payload", "image/png")

    with pytest.raises(StoragePathError):
        storage.resolve_path(unsafe_key)

    # Garante que nada foi gravado dentro nem fora da raiz
    assert list(root.rglob("*")) == []
    assert list(tmp_path.iterdir()) == [root]


def test_local_storage_wraps_not_found_and_os_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorageAdapter(tmp_path)

    with pytest.raises(StorageObjectNotFoundError):
        storage.read("documents/nfe/missing.pdf")

    def boom_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", boom_write)
    with pytest.raises(StorageError, match="disk full"):
        storage.save("documents/nfe/fail.pdf", b"pdf", "application/pdf")


def test_r2_storage_wraps_not_found_and_sdk_errors() -> None:
    adapter = R2StorageAdapter(
        endpoint_url="https://example.r2.cloudflarestorage.com",
        public_bucket_name="catalog",
        private_bucket_name="private",
        access_key_id="key",
        secret_access_key="secret",
    )

    class FakeClientError(Exception):
        def __init__(self, code: str, status_code: int) -> None:
            super().__init__(code)
            self.response = {
                "Error": {"Code": code},
                "ResponseMetadata": {"HTTPStatusCode": status_code},
            }

    class FakeR2Client:
        def put_object(self, **_kwargs: object) -> None:
            raise FakeClientError("InternalError", 500)

        def get_object(self, **kwargs: object) -> dict[str, object]:
            if kwargs["Key"] == "missing.pdf":
                raise FakeClientError("NoSuchKey", 404)
            raise FakeClientError("AccessDenied", 403)

        def delete_object(self, **_kwargs: object) -> None:
            raise RuntimeError("network timeout")

    adapter._client = FakeR2Client()

    with pytest.raises(StorageError):
        adapter.save("documents/nfe/a.pdf", b"pdf", "application/pdf")

    with pytest.raises(StorageObjectNotFoundError):
        adapter.read("missing.pdf")

    with pytest.raises(StorageError) as exc_info:
        adapter.read("forbidden.pdf")
    assert not isinstance(exc_info.value, StorageObjectNotFoundError)

    with pytest.raises(StorageError):
        adapter.delete("documents/nfe/a.pdf")


def test_r2_storage_wraps_client_init_invalid_region_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    try:
        from botocore.exceptions import InvalidRegionError  # type: ignore[import-not-found]
    except ImportError:

        class InvalidRegionError(Exception):  # type: ignore[no-redef]
            def __init__(self, region_name: str) -> None:
                super().__init__(f"Invalid region: {region_name}")

    fake_boto3 = ModuleType("boto3")

    def fake_client(*_args: object, **_kwargs: object) -> object:
        raise InvalidRegionError(region_name="bad region!")

    fake_boto3.client = fake_client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)

    adapter = R2StorageAdapter(
        endpoint_url="https://example.r2.cloudflarestorage.com",
        public_bucket_name="catalog",
        private_bucket_name="private",
        access_key_id="key",
        secret_access_key="secret",
        region="bad region!",
    )

    with pytest.raises(StorageError):
        adapter.save("documents/nfe/a.pdf", b"pdf", "application/pdf")

    with pytest.raises(StorageError) as read_exc:
        adapter.read("documents/nfe/a.pdf")
    assert not isinstance(read_exc.value, StorageObjectNotFoundError)

    with pytest.raises(StorageError):
        adapter.exists("documents/nfe/a.pdf")

    with pytest.raises(StorageError):
        adapter.delete("documents/nfe/a.pdf")


def test_local_storage_wraps_permission_error_during_path_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorageAdapter(tmp_path)

    def boom_resolve(self: Path, strict: bool = False) -> Path:
        raise PermissionError("access denied")

    monkeypatch.setattr(Path, "resolve", boom_resolve)

    with pytest.raises(StorageError, match="access denied"):
        storage.save("documents/nfe/a.pdf", b"pdf", "application/pdf")

    with pytest.raises(StorageError, match="access denied") as read_exc:
        storage.read("documents/nfe/a.pdf")
    assert not isinstance(read_exc.value, StorageObjectNotFoundError)

    with pytest.raises(StorageError, match="access denied"):
        storage.exists("documents/nfe/a.pdf")

    with pytest.raises(StorageError, match="access denied"):
        storage.delete("documents/nfe/a.pdf")

    # Chaves inválidas continuam levantando StoragePathError (não engolidas por OSError)
    with pytest.raises(StoragePathError):
        storage.read("../escape.pdf")
