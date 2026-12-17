from app.core.config import Settings, settings
from app.services.storage.base import (
    StorageAdapter,
    StorageError,
    StorageObjectNotFoundError,
    StoragePathError,
    validate_storage_key,
)
from app.services.storage.local import LocalStorageAdapter
from app.services.storage.r2 import R2StorageAdapter


def get_storage_adapter(app_settings: Settings | None = None) -> StorageAdapter:
    cfg = app_settings or settings
    if cfg.storage_backend == "local":
        return LocalStorageAdapter(cfg.local_storage_dir)
    if cfg.storage_backend == "r2":
        secret = (
            cfg.r2_secret_access_key.get_secret_value()
            if cfg.r2_secret_access_key is not None
            else ""
        )
        return R2StorageAdapter(
            endpoint_url=cfg.r2_endpoint_url,
            public_bucket_name=cfg.r2_public_bucket_name,
            private_bucket_name=cfg.r2_private_bucket_name,
            access_key_id=cfg.r2_access_key_id,
            secret_access_key=secret,
        )
    raise StorageError(f"Unsupported STORAGE_BACKEND: {cfg.storage_backend!r}")


def get_storage_adapter_dep() -> StorageAdapter:
    """Dependência FastAPI sem parâmetros (evita expor Settings no body/OpenAPI)."""
    return get_storage_adapter()


__all__ = [
    "LocalStorageAdapter",
    "R2StorageAdapter",
    "StorageAdapter",
    "StorageError",
    "StorageObjectNotFoundError",
    "StoragePathError",
    "get_storage_adapter",
    "get_storage_adapter_dep",
    "validate_storage_key",
]
