from typing import Any

from app.services.storage.base import (
    StorageAdapter,
    StorageError,
    StorageObjectNotFoundError,
    validate_storage_key,
)

try:
    from botocore.exceptions import BotoCoreError, ClientError  # type: ignore[import-not-found]

    _R2_SDK_ERRORS: tuple[type[Exception], ...] = (ClientError, BotoCoreError)
except ImportError:  # pragma: no cover - botocore é opcional em dev/test
    _R2_SDK_ERRORS = ()


def _is_r2_not_found(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error") or {}
        code = str(error.get("Code", ""))
        status_code = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
        if code in {"404", "NoSuchKey", "NotFound"} or status_code == 404:
            return True
    return False


class R2StorageAdapter(StorageAdapter):
    """Cloudflare R2 (S3-compatible) storage adapter."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        bucket_name: str,
        access_key_id: str,
        secret_access_key: str,
        region: str = "auto",
    ) -> None:
        missing = [
            name
            for name, val in (
                ("R2_ENDPOINT_URL", endpoint_url),
                ("R2_BUCKET_NAME", bucket_name),
                ("R2_ACCESS_KEY_ID", access_key_id),
                ("R2_SECRET_ACCESS_KEY", secret_access_key),
            )
            if not val
        ]
        if missing:
            raise StorageError(
                "Missing required Cloudflare R2 configuration: " + ", ".join(missing)
            )

        self.bucket_name = bucket_name
        self._endpoint_url = endpoint_url
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._region = region
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import boto3  # type: ignore[import-not-found]
            except ImportError as exc:
                raise StorageError(
                    "boto3 is required when STORAGE_BACKEND=r2. Install boto3 first."
                ) from exc

            self._client = boto3.client(
                "s3",
                endpoint_url=self._endpoint_url,
                aws_access_key_id=self._access_key_id,
                aws_secret_access_key=self._secret_access_key,
                region_name=self._region,
            )
        return self._client

    def save(self, file_key: str, data: bytes, content_type: str) -> str:
        normalized = validate_storage_key(file_key)
        try:
            client = self._get_client()
            client.put_object(
                Bucket=self.bucket_name,
                Key=normalized,
                Body=data,
                ContentType=content_type,
            )
        except StorageError:
            raise
        except (*_R2_SDK_ERRORS, Exception) as exc:
            raise StorageError("Failed to save object in R2.") from exc
        return normalized

    def exists(self, file_key: str) -> bool:
        normalized = validate_storage_key(file_key)
        try:
            client = self._get_client()
            client.head_object(Bucket=self.bucket_name, Key=normalized)
            return True
        except StorageError:
            raise
        except (*_R2_SDK_ERRORS, Exception) as exc:
            # Só "não encontrado" vira False. Falhas de rede/credencial não podem
            # ser confundidas com "arquivo inexistente": propagam como StorageError.
            if _is_r2_not_found(exc):
                return False
            raise StorageError("Failed to check object existence in R2.") from exc

    def read(self, file_key: str) -> bytes:
        normalized = validate_storage_key(file_key)
        try:
            client = self._get_client()
            resp = client.get_object(Bucket=self.bucket_name, Key=normalized)
            return bytes(resp["Body"].read())
        except StorageError:
            raise
        except (*_R2_SDK_ERRORS, Exception) as exc:
            if _is_r2_not_found(exc):
                raise StorageObjectNotFoundError(
                    f"Object not found in R2: {normalized}"
                ) from exc
            raise StorageError("Failed to read object from R2.") from exc

    def delete(self, file_key: str) -> None:
        normalized = validate_storage_key(file_key)
        try:
            client = self._get_client()
            client.delete_object(Bucket=self.bucket_name, Key=normalized)
        except StorageError:
            raise
        except (*_R2_SDK_ERRORS, Exception) as exc:
            raise StorageError("Failed to delete object from R2.") from exc
