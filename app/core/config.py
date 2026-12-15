from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Ambientes em que configurações relaxadas (cookie sem Secure) são aceitas.
# Qualquer outro valor de APP_ENV (inclusive erros de digitação) é tratado
# como produção — falha segura.
NON_PRODUCTION_ENVS = frozenset({"development", "test"})

MIN_JWT_SECRET_LENGTH = 32
MIN_WEBHOOK_SECRET_LENGTH = 32
DEFAULT_MOCK_WEBHOOK_SECRET = "dev-mock-webhook-secret"

# Valores de exemplo/legados que nunca podem ser usados fora do dev local.
KNOWN_INSECURE_SECRETS = frozenset(
    {
        "dev-insecure-secret-key-change-in-production-32bytes",
        "change-me-to-a-long-random-secret-key-in-production",
        DEFAULT_MOCK_WEBHOOK_SECRET,
    }
)
INSECURE_SECRET_MARKERS = ("change-me", "changeme", "insecure", "example", "secret-key")


def _validate_production_secret(
    env_name: str, secret: str, *, min_length: int
) -> list[str]:
    errors: list[str] = []
    if not secret.strip() or len(secret) < min_length:
        errors.append(
            f"{env_name} é obrigatório e deve ter pelo menos {min_length} caracteres em produção."
        )
        return errors

    lowered = secret.lower()
    if secret in KNOWN_INSECURE_SECRETS or any(
        marker in lowered for marker in INSECURE_SECRET_MARKERS
    ):
        errors.append(
            f"{env_name} usa um valor de exemplo/previsível. Gere uma chave "
            "aleatória, ex.: python -c \"import secrets; print(secrets.token_urlsafe(64))\""
        )
    if len(set(secret)) < 10:
        errors.append(f"{env_name} tem baixa entropia (poucos caracteres distintos).")
    return errors


class Settings(BaseSettings):
    app_name: str = "Ecommerce Almofadas API"
    app_env: str = "production"
    database_url: str = (
        "postgresql+psycopg://postgres:postgres@localhost:5433/ecommerce_almofadas"
    )

    # Obrigatória, sem fallback: a aplicação não inicia sem JWT_SECRET_KEY.
    jwt_secret_key: SecretStr = Field(min_length=MIN_JWT_SECRET_LENGTH)
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_expire_hours: int = Field(default=24, gt=0)

    cookie_name: str = "access_token"
    # Seguro por padrão; só pode ser desligado explicitamente em dev/test.
    cookie_secure: bool = True
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    # Origens explícitas separadas por vírgula; em produção não há padrão.
    cors_origins: str = ""

    # Object Storage (arquivos nunca ficam em BLOB no PostgreSQL)
    storage_backend: Literal["local", "r2"] = "local"
    local_storage_dir: str = "storage"
    r2_endpoint_url: str = ""
    r2_bucket_name: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: SecretStr | None = None
    r2_region: str = "auto"
    # URL pública opcional (CDN / domínio dedicado restrito ao prefixo catalog/).
    # Quando vazio, as imagens do catálogo são servidas pelo endpoint público do FastAPI.
    catalog_public_base_url: str = ""

    upload_max_size_bytes: int = Field(default=10 * 1024 * 1024, gt=0)

    # Provedores externos (isolados em app/services/ com implementação Mock inicial)
    shipping_provider: Literal["mock"] = "mock"
    invoice_provider: Literal["mock", "bling"] = "mock"
    payment_provider: Literal["mock", "mercadopago", "asaas", "stripe"] = "mock"
    payment_webhook_secret: SecretStr = Field(
        default=SecretStr(DEFAULT_MOCK_WEBHOOK_SECRET)
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() not in NON_PRODUCTION_ENVS

    @model_validator(mode="after")
    def _validate_security(self) -> "Settings":
        if self.cookie_samesite == "none" and not self.cookie_secure:
            raise ValueError("COOKIE_SAMESITE=none exige COOKIE_SECURE=true.")

        if not self.is_production:
            return self

        errors: list[str] = []

        errors.extend(
            _validate_production_secret(
                "JWT_SECRET_KEY",
                self.jwt_secret_key.get_secret_value(),
                min_length=MIN_JWT_SECRET_LENGTH,
            )
        )

        if self.payment_provider == "mock":
            errors.append(
                "PAYMENT_PROVIDER não pode ser 'mock' em produção."
            )

        if self.invoice_provider == "mock":
            errors.append(
                "INVOICE_PROVIDER não pode ser 'mock' em produção."
            )

        errors.extend(
            _validate_production_secret(
                "PAYMENT_WEBHOOK_SECRET",
                self.payment_webhook_secret.get_secret_value(),
                min_length=MIN_WEBHOOK_SECRET_LENGTH,
            )
        )

        if not self.cookie_secure:
            errors.append("COOKIE_SECURE deve ser true em produção.")

        if self.storage_backend != "r2":
            errors.append(
                "STORAGE_BACKEND deve ser 'r2' em produção (storage 'local' não é permitido)."
            )
        else:
            r2_secret = (
                self.r2_secret_access_key.get_secret_value().strip()
                if self.r2_secret_access_key is not None
                else ""
            )
            missing_r2 = [
                env_name
                for env_name, val in (
                    ("R2_ENDPOINT_URL", self.r2_endpoint_url.strip()),
                    ("R2_BUCKET_NAME", self.r2_bucket_name.strip()),
                    ("R2_ACCESS_KEY_ID", self.r2_access_key_id.strip()),
                    ("R2_SECRET_ACCESS_KEY", r2_secret),
                )
                if not val
            ]
            if missing_r2:
                errors.append(
                    "Credenciais obrigatórias do Cloudflare R2 ausentes em produção: "
                    + ", ".join(missing_r2)
                )

        if errors:
            raise ValueError(
                f"Configuração insegura para APP_ENV={self.app_env!r}: " + " | ".join(errors)
            )
        return self


settings = Settings()
