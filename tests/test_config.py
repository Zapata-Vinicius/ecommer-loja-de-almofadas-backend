import secrets

from pydantic import ValidationError
import pytest

from app.core.config import Settings

STRONG_SECRET = secrets.token_urlsafe(64)
STRONG_WEBHOOK_SECRET = secrets.token_urlsafe(64)

VALID_R2_CONFIG: dict[str, object] = {
    "storage_backend": "r2",
    "r2_endpoint_url": "https://account-id.r2.cloudflarestorage.com",
    "r2_public_bucket_name": "ecommerce-catalog",
    "r2_private_bucket_name": "ecommerce-private",
    "r2_access_key_id": "r2-access-key-id",
    "r2_secret_access_key": "r2-secret-access-key-value",
    "r2_public_base_url": "https://img.example.com",
}

VALID_PAYMENT_PROD_CONFIG: dict[str, object] = {
    "payment_provider": "mercadopago",
    "payment_webhook_secret": STRONG_WEBHOOK_SECRET,
    "mercadopago_access_token": "test-configured-token",
    "mercadopago_env": "production",
    "backend_public_url": "https://api.example.com",
}

VALID_INVOICE_PROD_CONFIG: dict[str, object] = {
    "invoice_provider": "bling",
}

VALID_PROD_CONFIG: dict[str, object] = {
    **VALID_R2_CONFIG,
    **VALID_PAYMENT_PROD_CONFIG,
    "email_provider": "resend",
    "email_from": "loja@example.com",
    "resend_api_key": "re_test-only-key",
    "frontend_url": "https://loja.example.com",
    **VALID_INVOICE_PROD_CONFIG,
    "cors_origins": ["https://loja.example.com"],
}


@pytest.fixture(autouse=True)
def clear_environment_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENVIRONMENT")
    monkeypatch.delenv("ENABLE_API_DOCS")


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


def test_melhorenvio_requires_live_environment_in_production() -> None:
    params = dict(
        **VALID_PROD_CONFIG, app_env="development", environment="production",
        jwt_secret_key=STRONG_SECRET, cookie_secure=True, shipping_provider="melhorenvio",
        melhor_envio_token="test-only-token", melhor_envio_origin_cep="01001000",
        melhor_envio_user_agent="Test (test@example.org)",
    )
    with pytest.raises(ValidationError, match="MELHOR_ENVIO_ENV") as exc:
        make_settings(**params, melhor_envio_env="sandbox")
    assert "test-only-token" not in repr(exc.value.errors())
    assert "test-only-token" not in exc.value.json()
    assert make_settings(**params, melhor_envio_env="production").is_production


def test_production_rejects_insecure_cookie() -> None:
    with pytest.raises(ValidationError, match="COOKIE_SECURE"):
        make_settings(app_env="production", jwt_secret_key=STRONG_SECRET, cookie_secure=False)


def test_unknown_env_is_treated_as_production() -> None:
    with pytest.raises(ValidationError, match="COOKIE_SECURE"):
        make_settings(app_env="prod", jwt_secret_key=STRONG_SECRET, cookie_secure=False)


def test_cookie_secure_defaults_to_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    s = make_settings(app_env="production", jwt_secret_key=STRONG_SECRET, **VALID_PROD_CONFIG)
    assert s.cookie_secure is True


def test_samesite_none_requires_secure() -> None:
    with pytest.raises(ValidationError, match="COOKIE_SAMESITE"):
        make_settings(
            app_env="development",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=False,
            cookie_samesite="none",
        )


@pytest.mark.parametrize("url", [
    "", "http://store.example", "https://user@store.example",
    "https://store.example/?token=1", "https://store.example/#fragment",
    "https://store.example:invalid", "https://store.example\\other",
])
def test_production_email_requires_safe_frontend(url):
    with pytest.raises(ValidationError, match="FRONTEND_URL"):
        make_settings(app_env="production", jwt_secret_key=STRONG_SECRET, cookie_secure=True,
                      **{**VALID_PROD_CONFIG, "frontend_url": url})


def test_production_email_forbids_console():
    with pytest.raises(ValidationError, match="EMAIL_PROVIDER"):
        make_settings(app_env="production", jwt_secret_key=STRONG_SECRET, cookie_secure=True,
                      **{**VALID_PROD_CONFIG, "email_provider": "console"})


def test_valid_production_config_is_accepted() -> None:
    s = make_settings(
        app_env="production",
        jwt_secret_key=STRONG_SECRET,
        cookie_secure=True,
        **VALID_PROD_CONFIG,
    )
    assert s.is_production is True
    assert s.storage_backend == "r2"
    assert s.payment_provider == "mercadopago"
    assert s.invoice_provider == "bling"


@pytest.mark.parametrize(
    ("override", "error"),
    [
        ({"mercadopago_access_token": " "}, "MERCADOPAGO_ACCESS_TOKEN"),
        ({"backend_public_url": "http://localhost:8000"}, "BACKEND_PUBLIC_URL"),
        ({"payment_webhook_secret": "dev-mock-webhook-secret"}, "PAYMENT_WEBHOOK_SECRET"),
    ],
)
def test_mercadopago_rejects_invalid_configuration(override, error) -> None:
    config = {**VALID_PAYMENT_PROD_CONFIG, **override}
    with pytest.raises(ValidationError, match=error) as caught:
        make_settings(app_env="development", jwt_secret_key=STRONG_SECRET, **config)
    assert STRONG_WEBHOOK_SECRET not in str(caught.value)
    assert "test-configured-token" not in str(caught.value)


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+psycopg"])
def test_database_driver_normalization(scheme: str) -> None:
    suffix = "://user:p%25ss@localhost/db?sslmode=require&application_name=stage%208"
    cfg = make_settings(jwt_secret_key=STRONG_SECRET, database_url=scheme + suffix)
    assert cfg.database_url == "postgresql+psycopg" + suffix


@pytest.mark.parametrize("origins", ['[" https://loja.example.com/// "]', " https://loja.example.com/ , "])
def test_staging_defaults_and_cors_from_environment(monkeypatch, origins) -> None:
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("CORS_ORIGINS", origins)
    monkeypatch.delenv("COOKIE_SECURE")
    cfg = make_settings(jwt_secret_key=STRONG_SECRET, payment_webhook_secret=STRONG_WEBHOOK_SECRET)
    assert cfg.cors_origins == ["https://loja.example.com"]
    assert cfg.cookie_secure is True
    assert cfg.enable_api_docs is False
    assert cfg.storage_backend == "local"


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("origins", ["*", '["*"]', "", "[]"])
def test_deployed_environment_rejects_missing_or_wildcard_cors(environment, origins) -> None:
    config = {**VALID_PROD_CONFIG, "cors_origins": origins}
    with pytest.raises(ValidationError, match="CORS_ORIGINS"):
        make_settings(environment=environment, jwt_secret_key=STRONG_SECRET, **config)


@pytest.mark.parametrize("secret", ["", "short", "dev-insecure-secret-key-change-in-production-32bytes"])
def test_staging_rejects_weak_jwt_key(secret: str) -> None:
    with pytest.raises(ValidationError, match="jwt_secret_key|JWT_SECRET_KEY"):
        make_settings(environment="staging", jwt_secret_key=secret, **VALID_PROD_CONFIG)


@pytest.mark.parametrize(
    "missing",
    ["r2_access_key_id", "r2_secret_access_key", "r2_public_bucket_name",
     "r2_private_bucket_name", "r2_public_base_url", "r2_endpoint_url"],
)
def test_r2_missing_config_fails_even_in_development(missing: str) -> None:
    config = {**VALID_R2_CONFIG, missing: ""}
    with pytest.raises(ValidationError, match=missing.upper()):
        make_settings(environment="development", jwt_secret_key=STRONG_SECRET, **config)


def test_r2_staging_rejects_insecure_public_base_url() -> None:
    config = {**VALID_PROD_CONFIG, "r2_public_base_url": "http://img.example.com"}
    with pytest.raises(ValidationError, match="R2_PUBLIC_BASE_URL"):
        make_settings(environment="staging", jwt_secret_key=STRONG_SECRET, **config)


def test_r2_rejects_shared_bucket() -> None:
    config = {**VALID_R2_CONFIG, "r2_private_bucket_name": " ecommerce-catalog "}
    with pytest.raises(ValidationError, match="devem ser distintos"):
        make_settings(environment="development", jwt_secret_key=STRONG_SECRET, **config)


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


def test_production_rejects_mock_payment_provider() -> None:
    with pytest.raises(ValidationError, match="PAYMENT_PROVIDER"):
        make_settings(
            app_env="production",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=True,
            **VALID_R2_CONFIG,
            payment_provider="mock",
            payment_webhook_secret=STRONG_WEBHOOK_SECRET,
        )


def test_production_rejects_default_webhook_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAYMENT_WEBHOOK_SECRET", raising=False)
    with pytest.raises(ValidationError, match="PAYMENT_WEBHOOK_SECRET"):
        make_settings(
            app_env="production",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=True,
            **VALID_R2_CONFIG,
            payment_provider="mercadopago",
        )


@pytest.mark.parametrize(
    "weak_webhook_secret",
    [
        "",
        " " * 40,
        "curta",
        "dev-mock-webhook-secret",
        "dev-insecure-secret-key-change-in-production-32bytes",
        "change-me-to-a-long-random-secret-key-in-production",
        "a" * 64,
    ],
)
def test_production_rejects_weak_webhook_secret(weak_webhook_secret: str) -> None:
    with pytest.raises(ValidationError, match="PAYMENT_WEBHOOK_SECRET"):
        make_settings(
            app_env="production",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=True,
            **VALID_R2_CONFIG,
            payment_provider="mercadopago",
            payment_webhook_secret=weak_webhook_secret,
        )


@pytest.mark.parametrize("env_name", ["development", "test"])
def test_non_production_allows_mock_payment_and_default_webhook_secret(
    monkeypatch: pytest.MonkeyPatch, env_name: str
) -> None:
    monkeypatch.delenv("PAYMENT_PROVIDER", raising=False)
    monkeypatch.delenv("PAYMENT_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("INVOICE_PROVIDER", raising=False)
    s = make_settings(app_env=env_name, jwt_secret_key=STRONG_SECRET, cookie_secure=False)
    assert s.is_production is False
    assert s.payment_provider == "mock"
    assert s.invoice_provider == "mock"
    assert s.payment_webhook_secret.get_secret_value() == "dev-mock-webhook-secret"


def test_production_rejects_mock_invoice_provider() -> None:
    with pytest.raises(ValidationError, match="INVOICE_PROVIDER"):
        make_settings(
            app_env="production",
            jwt_secret_key=STRONG_SECRET,
            cookie_secure=True,
            **VALID_R2_CONFIG,
            **VALID_PAYMENT_PROD_CONFIG,
            invoice_provider="mock",
        )
