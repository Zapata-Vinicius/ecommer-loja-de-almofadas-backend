from io import BytesIO
import secrets
from unittest.mock import ANY, Mock

import boto3
from botocore.exceptions import ClientError
import pytest

from app.core.config import Settings
from app.services.storage.base import StorageError, StoragePathError
from app.services.storage.r2 import build_r2_public_url
from app.services.storage_service import get_storage_adapter


@pytest.fixture
def r2_config():
    return Settings(
        _env_file=None,
        environment="development",
        jwt_secret_key=secrets.token_urlsafe(64),
        storage_backend="r2",
        r2_account_id="account",
        r2_access_key_id="key",
        r2_secret_access_key="secret",
        r2_public_bucket_name="catalog",
        r2_private_bucket_name="private",
        r2_public_base_url=" https://images.example.com//shop/// ",
    )


@pytest.fixture
def s3(monkeypatch):
    client = Mock()
    factory = Mock(return_value=client)
    monkeypatch.setattr(boto3, "client", factory)
    return client, factory


def test_r2_upload_metadata_and_public_url(r2_config, s3):
    client, factory = s3
    storage = get_storage_adapter(r2_config)
    key = "catalog/products/sample/banner hero.webp"
    assert storage.save(key, b"webp", "image/webp") == key
    factory.assert_called_once_with(
        "s3", endpoint_url="https://account.r2.cloudflarestorage.com",
        aws_access_key_id="key", aws_secret_access_key="secret", region_name="auto", config=ANY,
    )
    config = factory.call_args.kwargs["config"]
    assert config.connect_timeout == 5
    assert config.read_timeout == 15
    assert config.retries == {"max_attempts": 2, "mode": "standard"}
    client.put_object.assert_called_once_with(
        Bucket="catalog", Key=key, Body=b"webp", ContentType="image/webp",
        CacheControl="public, max-age=3600",
    )
    assert build_r2_public_url(r2_config.r2_public_base_url, key) == (
        "https://images.example.com/shop/catalog/products/sample/banner%20hero.webp"
    )


@pytest.mark.parametrize(
    "key, bucket, content_type, cache_control",
    [
        ("collections/id/banner.webp", "catalog", "image/webp", "public, max-age=3600"),
        ("uploads/prints/user/image.png", "private", "image/png", "private, no-store"),
        ("documents/nfe/order.pdf", "private", "application/pdf", "private, no-store"),
        ("documents/labels/order.pdf", "private", "application/pdf", "private, no-store"),
    ],
)
def test_all_r2_operations_use_the_same_bucket(r2_config, s3, key, bucket, content_type, cache_control):
    client, _ = s3
    body = BytesIO(b"payload")
    client.get_object.return_value = {"Body": body}
    storage = get_storage_adapter(r2_config)
    assert storage.save(key, b"payload", content_type) == key
    client.put_object.assert_called_once_with(
        Bucket=bucket, Key=key, Body=b"payload", ContentType=content_type, CacheControl=cache_control,
    )
    assert storage.exists(key)
    assert storage.read(key) == b"payload"
    assert body.closed
    storage.delete(key)
    for method in (client.head_object, client.get_object, client.delete_object):
        method.assert_called_once_with(Bucket=bucket, Key=key)
    if bucket == "private":
        with pytest.raises(StoragePathError, match="Private storage keys"):
            build_r2_public_url(r2_config.r2_public_base_url, key)


@pytest.mark.parametrize("code", ["NoSuchKey", "404"])
def test_r2_delete_missing_object_is_idempotent(r2_config, s3, code):
    client, _ = s3
    client.delete_object.side_effect = ClientError({"Error": {"Code": code}}, "DeleteObject")
    get_storage_adapter(r2_config).delete("catalog/missing.webp")


def test_r2_delete_logs_and_propagates_access_denied(r2_config, s3, caplog):
    client, _ = s3
    client.delete_object.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "DeleteObject")
    with pytest.raises(StorageError):
        get_storage_adapter(r2_config).delete("catalog/old.webp")
    assert "Failed to delete object from R2" in caplog.text


@pytest.mark.parametrize("key", ["../file.webp", "/file.webp", r"C:\file.webp", "dir/null\x00.webp", "dir/.. /file.webp"])
def test_r2_rejects_invalid_keys_before_calling_s3(r2_config, s3, key):
    _, factory = s3
    storage = get_storage_adapter(r2_config)
    for operation in (storage.exists, storage.read, storage.delete):
        with pytest.raises(StoragePathError):
            operation(key)
    with pytest.raises(StoragePathError):
        storage.save(key, b"webp", "image/webp")
    factory.assert_not_called()
