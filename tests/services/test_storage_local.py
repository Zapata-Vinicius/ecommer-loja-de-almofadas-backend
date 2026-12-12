from pathlib import Path

import pytest

from app.services.storage.base import StoragePathError
from app.services.storage.local import LocalStorageAdapter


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
