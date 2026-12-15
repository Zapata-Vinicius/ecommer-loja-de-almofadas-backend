from pathlib import Path

from app.services.storage.base import (
    StorageAdapter,
    StorageError,
    StorageObjectNotFoundError,
    StoragePathError,
    validate_storage_key,
)


class LocalStorageAdapter(StorageAdapter):
    """Filesystem-backed storage adapter confined strictly to base_dir."""

    def __init__(self, base_dir: Path | str) -> None:
        self.base_dir = Path(base_dir).resolve()

    def resolve_path(self, file_key: str) -> Path:
        normalized = validate_storage_key(file_key)
        target = (self.base_dir / normalized).resolve()

        if target == self.base_dir or not target.is_relative_to(self.base_dir):
            raise StoragePathError(
                "Resolved path escapes the configured LOCAL_STORAGE_DIR."
            )
        return target

    def save(self, file_key: str, data: bytes, content_type: str) -> str:
        normalized = validate_storage_key(file_key)
        try:
            target = self.resolve_path(normalized)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            raise StorageError(
                f"Failed to save object in local storage: {exc}"
            ) from exc
        return normalized

    def exists(self, file_key: str) -> bool:
        try:
            target = self.resolve_path(file_key)
            return target.is_file()
        except OSError as exc:
            raise StorageError(
                f"Failed to check object existence in local storage: {exc}"
            ) from exc

    def read(self, file_key: str) -> bytes:
        try:
            target = self.resolve_path(file_key)
            return target.read_bytes()
        except FileNotFoundError as exc:
            raise StorageObjectNotFoundError(
                f"Object not found in local storage: {file_key}"
            ) from exc
        except OSError as exc:
            raise StorageError(
                f"Failed to read object from local storage: {exc}"
            ) from exc

    def delete(self, file_key: str) -> None:
        try:
            target = self.resolve_path(file_key)
            if target.is_file():
                target.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise StorageError(
                f"Failed to delete object from local storage: {exc}"
            ) from exc
