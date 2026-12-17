from contextlib import closing
import logging
from typing import Any
from urllib.parse import quote

from botocore.config import Config

from app.services.storage.base import (
    StorageAdapter,
    StorageError,
    StorageObjectNotFoundError,
    StoragePathError,
    is_public_catalog_key,
    validate_storage_key,
)

logger = logging.getLogger(__name__)
PUBLIC_CACHE_CONTROL = "public, max-age=3600"
PRIVATE_CACHE_CONTROL = "private, no-store"


def build_r2_public_url(base_url: str, file_key: str) -> str:
    normalized = validate_storage_key(file_key)
    if not is_public_catalog_key(normalized):
        raise StoragePathError("Private storage keys cannot have a public URL.")
    return f"{base_url.rstrip('/')}/{quote(normalized, safe='/')}"


def _is_r2_not_found(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error") or {}
        code = str(error.get("Code", ""))
        status_code = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
        if code in {"404", "NoSuchKey", "NotFound"} or (not code and status_code == 404):
            return True
    return False


class R2StorageAdapter(StorageAdapter):
    """Cloudflare R2 (S3-compatible) storage adapter."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        public_bucket_name: str,
        private_bucket_name: str,
        access_key_id: str,
        secret_access_key: str,
        region: str = "auto",
    ) -> None:
        missing = [
            name
            for name, val in (
                ("R2_ENDPOINT_URL", endpoint_url),
                ("R2_PUBLIC_BUCKET_NAME", public_bucket_name.strip()),
                ("R2_PRIVATE_BUCKET_NAME", private_bucket_name.strip()),
                ("R2_ACCESS_KEY_ID", access_key_id),
                ("R2_SECRET_ACCESS_KEY", secret_access_key),
            )
            if not val
        ]
        if missing:
            raise StorageError(
                "Missing required Cloudflare R2 configuration: " + ", ".join(missing)
            )

        self._public_bucket = public_bucket_name.strip()
        self._private_bucket = private_bucket_name.strip()
        if self._public_bucket == self._private_bucket:
            raise StorageError("Public and private R2 buckets must be distinct.")
        self._endpoint_url = endpoint_url
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._region = region
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client(
                "s3",
                endpoint_url=self._endpoint_url,
                aws_access_key_id=self._access_key_id,
                aws_secret_access_key=self._secret_access_key,
                region_name=self._region,
                config=Config(connect_timeout=5, read_timeout=15, retries={"max_attempts": 2, "mode": "standard"}),
            )
        return self._client

    def _bucket_for_key(self, normalized: str) -> str:
        return self._public_bucket if is_public_catalog_key(normalized) else self._private_bucket

    def save(self, file_key: str, data: bytes, content_type: str) -> str:
        normalized = validate_storage_key(file_key)
        try:
            client = self._get_client()
            client.put_object(
                Bucket=self._bucket_for_key(normalized),
                Key=normalized,
                Body=data,
                ContentType=content_type,
                CacheControl=PUBLIC_CACHE_CONTROL if is_public_catalog_key(normalized) else PRIVATE_CACHE_CONTROL,
            )
        except Exception as exc:
            raise StorageError("Failed to save object in R2.") from exc
        return normalized

    def exists(self, file_key: str) -> bool:
        normalized = validate_storage_key(file_key)
        try:
            client = self._get_client()
            client.head_object(Bucket=self._bucket_for_key(normalized), Key=normalized)
            return True
        except Exception as exc:
            # Só "não encontrado" vira False. Falhas de rede/credencial não podem
            # ser confundidas com "arquivo inexistente": propagam como StorageError.
            if _is_r2_not_found(exc):
                return False
            raise StorageError("Failed to check object existence in R2.") from exc

    def read(self, file_key: str) -> bytes:
        normalized = validate_storage_key(file_key)
        try:
            client = self._get_client()
            response = client.get_object(Bucket=self._bucket_for_key(normalized), Key=normalized)
            with closing(response["Body"]) as body:
                return body.read()
        except Exception as exc:
            if _is_r2_not_found(exc):
                raise StorageObjectNotFoundError(
                    f"Object not found in R2: {normalized}"
                ) from exc
            raise StorageError("Failed to read object from R2.") from exc

    def delete(self, file_key: str) -> None:
        normalized = validate_storage_key(file_key)
        try:
            client = self._get_client()
            client.delete_object(Bucket=self._bucket_for_key(normalized), Key=normalized)
        except Exception as exc:
            if _is_r2_not_found(exc):
                return
            logger.warning("Failed to delete object from R2 (%s).", type(exc).__name__)
            raise StorageError("Failed to delete object from R2.") from exc
