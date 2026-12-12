from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Ambientes em que configurações relaxadas (cookie sem Secure) são aceitas.
# Qualquer outro valor de APP_ENV (inclusive erros de digitação) é tratado
# como produção — falha segura.
NON_PRODUCTION_ENVS = frozenset({"development", "test"})

MIN_JWT_SECRET_LENGTH = 32

# Valores de exemplo/legados que nunca podem ser usados fora do dev local.
KNOWN_INSECURE_SECRETS = frozenset(
    {
        "dev-insecure-secret-key-change-in-production-32bytes",
        "change-me-to-a-long-random-secret-key-in-production",
    }
)
INSECURE_SECRET_MARKERS = ("change-me", "changeme", "insecure", "example", "secret-key")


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

    upload_max_size_bytes: int = Field(default=10 * 1024 * 1024, gt=0)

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

        secret = self.jwt_secret_key.get_secret_value()
        lowered = secret.lower()
        if secret in KNOWN_INSECURE_SECRETS or any(
            marker in lowered for marker in INSECURE_SECRET_MARKERS
        ):
            errors.append(
                "JWT_SECRET_KEY usa um valor de exemplo/previsível. Gere uma chave "
                "aleatória, ex.: python -c \"import secrets; print(secrets.token_urlsafe(64))\""
            )
        if len(set(secret)) < 10:
            errors.append("JWT_SECRET_KEY tem baixa entropia (poucos caracteres distintos).")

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
