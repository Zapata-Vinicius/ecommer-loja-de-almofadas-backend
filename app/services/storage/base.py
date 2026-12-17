from abc import ABC, abstractmethod
from ntpath import isreserved
from pathlib import PurePosixPath


class StorageError(Exception):
    """Base error for storage operations."""


class StoragePathError(StorageError):
    """Raised when a storage key is unsafe or escapes the storage root."""


class StorageObjectNotFoundError(StorageError):
    """Raised when the requested object does not exist in storage."""


def validate_storage_key(file_key: str) -> str:
    """Validate that file_key is a clean relative POSIX path without traversal."""
    if not file_key or "\x00" in file_key or "\\" in file_key:
        raise StoragePathError("Invalid storage key.")
    if file_key.startswith("/") or ":" in file_key:
        raise StoragePathError("Storage key must be a relative path.")

    parts = file_key.split("/")
    if any(
        part in ("", ".", "..") or isreserved(part) for part in parts
    ):
        raise StoragePathError("Storage key contains forbidden path segments.")

    return PurePosixPath(*parts).as_posix()


def is_public_catalog_key(file_key: str) -> bool:
    """Classify a validated key. Every namespace outside the catalog is private."""
    return file_key.startswith(("catalog/products/", "collections/"))


class StorageAdapter(ABC):
    @abstractmethod
    def save(self, file_key: str, data: bytes, content_type: str) -> str:
        """Persist bytes under file_key and return the canonical file_key."""

    @abstractmethod
    def exists(self, file_key: str) -> bool:
        """Return True if an object exists at file_key."""

    @abstractmethod
    def read(self, file_key: str) -> bytes:
        """Read and return raw bytes stored at file_key."""

    @abstractmethod
    def delete(self, file_key: str) -> None:
        """Remove object at file_key if it exists."""
