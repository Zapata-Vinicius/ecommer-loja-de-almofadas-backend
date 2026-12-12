import secrets

from pydantic import ValidationError
import pytest

from app.core.config import Settings

STRONG_SECRET = secrets.token_urlsafe(64)

VALID_R2_CONFIG: dict[str, object] = {
    "storage_backend": "r2",
    "r2_endpoint_url": "https://account-id.r2.cloudflarestorage.com",
    "r2_bucket_name": "ecommerce-almofadas-prod",
    "r2_access_key_id": "r2-access-key-id",
    "r2_secret_access_key": "r2-secret-access-key-value",
}


def make_settings(**overrides: object) -> Settings:
    # _env_file=None: ignora o .env local; kwargs têm precedência sobre env vars.
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def test_jwt_secret_is_required_without_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    with pytest.raises(ValidationError, match="jwt_secret_key"):
        make_settings(app_env="development")


def test_jwt_secret_rejects_short_value() -> None:
    with pytest.raises(ValidationError):
        make_settings(app_env="development", jwt_secret_key="curta")


def test_secret_is_not_exposed_in_repr() -> None:
    s = make_settings(app_env="development", jwt_secret_key=STRONG_SECRET, cookie_secure=False)
    assert STRONG_SECRET not in repr(s)
    assert STRONG_SECRET not in str(s.model_dump())


@pytest.mark.parametrize(
    "weak_secret",
    [
        "dev-insecure-secret-key-change-in-production-32bytes",
        "change-me-to-a-long-random-secret-key-in-production",
        "a" * 64,
    ],
)
def test_production_rejects_predictable_secret(weak_secret: str) -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        make_settings(app_env="production", jwt_secret_key=weak_secret, cookie_secure=True)


def test_production_rejects_insecure_cookie() -> None:
    with pytest.raises(ValidationError, match="COOKIE_SECURE"):
        make_settings(app_env="production", jwt_secret_key=STRONG_SECRET, cookie_secure=False)


def test_unknown_env_is_treated_as_production() -> None:
    with pytest.raises(ValidationError, match="COOKIE_SECURE"):
        make_settings(app_env="prod", jwt_secret_key=STRONG_SECRET, cookie_secure=False)


def test_cookie_secure_defaults_to_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    s = make_settings(app_env="production", jwt_secret_key=STRONG_SECRET, **VALID_R2_CONFIG)
    assert s.cookie_secure is True


def test_samesite_none_requires_secure() -> None:
    with pytest.raises(ValidationError, match="COOKIE_SAMESITE"):
        make_settings(
            app_env="development",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=False,
            cookie_samesite="none",
        )


def test_valid_production_config_is_accepted() -> None:
    s = make_settings(
        app_env="production",
        jwt_secret_key=STRONG_SECRET,
        cookie_secure=True,
        **VALID_R2_CONFIG,
    )
    assert s.is_production is True
    assert s.storage_backend == "r2"


def test_production_rejects_local_storage_backend() -> None:
    with pytest.raises(ValidationError, match="STORAGE_BACKEND"):
        make_settings(
            app_env="production",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=True,
            storage_backend="local",
        )


def test_production_requires_r2_credentials() -> None:
    with pytest.raises(ValidationError, match="R2_ENDPOINT_URL"):
        make_settings(
            app_env="production",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=True,
            storage_backend="r2",
        )


def test_development_allows_insecure_cookie_for_local_http() -> None:
    s = make_settings(app_env="development", jwt_secret_key=STRONG_SECRET, cookie_secure=False)
    assert s.is_production is False
    assert s.cookie_secure is False
    assert s.storage_backend == "local"
