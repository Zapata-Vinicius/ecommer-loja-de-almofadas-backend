from email.utils import getaddresses, parseaddr
import json
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import (
    Field,
    ModelWrapValidatorHandler,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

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
    environment: Literal["development", "test", "staging", "production"] | None = None
    database_url: str = (
        "postgresql+psycopg://postgres:postgres@localhost:5433/ecommerce_almofadas"
    )

    # Obrigatória, sem fallback: a aplicação não inicia sem JWT_SECRET_KEY.
    jwt_secret_key: SecretStr = Field(min_length=MIN_JWT_SECRET_LENGTH)
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_expire_hours: int = Field(default=24, gt=0)

    cookie_name: str = "access_token"
    cookie_secure: bool = Field(default_factory=lambda values: (
        values.get("environment") or values["app_env"]
    ).strip().lower() not in NON_PRODUCTION_ENVS)
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    cookie_domain: str | None = None
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    enable_api_docs: bool = Field(default_factory=lambda values: (
        values.get("environment") or values["app_env"]
    ).strip().lower() in NON_PRODUCTION_ENVS)

    # Object Storage (arquivos nunca ficam em BLOB no PostgreSQL)
    storage_backend: Literal["local", "r2"] = "local"
    local_storage_dir: str = "storage"
    r2_account_id: str = ""
    r2_endpoint_url: str = ""
    r2_public_bucket_name: str = ""
    r2_private_bucket_name: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: SecretStr | None = None
    r2_public_base_url: str = ""
    # URL pública opcional (CDN / domínio dedicado restrito ao prefixo catalog/).
    # Quando vazio, as imagens do catálogo são servidas pelo endpoint público do FastAPI.
    catalog_public_base_url: str = ""

    upload_max_size_bytes: int = Field(default=10 * 1024 * 1024, gt=0)

    # Provedores externos (isolados em app/services/ com implementação Mock inicial)
    shipping_provider: Literal["mock", "melhorenvio"] = "mock"
    invoice_provider: Literal["mock", "bling"] = "mock"
    payment_provider: Literal["mock", "mercadopago", "asaas", "stripe"] = "mock"
    payment_webhook_secret: SecretStr = Field(
        default=SecretStr(DEFAULT_MOCK_WEBHOOK_SECRET)
    )

    # Melhor Envio (Cotação real de frete)
    melhor_envio_env: Literal["sandbox", "production"] = "sandbox"
    melhor_envio_token: SecretStr | None = None
    melhor_envio_origin_cep: str | None = None
    melhor_envio_user_agent: str | None = None
    melhor_envio_allowed_services: Annotated[list[str], NoDecode] = Field(
        default_factory=list, validate_default=False
    )

    # Mercado Pago (Checkout Pro)
    mercadopago_access_token: SecretStr | None = None
    mercadopago_env: Literal["sandbox", "production"] = "sandbox"
    frontend_url: str = ""
    backend_public_url: str = ""

    # E-mail transacional e verificação de conta (Etapa 11)
    email_provider: Literal["console", "resend"] = "console"
    resend_api_key: SecretStr | None = None
    email_from: str | None = None
    email_verification_expire_hours: int = Field(default=24, gt=0)
    # Recuperação de senha (Etapa 12)
    password_reset_expire_minutes: int = Field(default=60, ge=5, le=1440)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    @property
    def environment_name(self) -> str:
        return (self.environment or self.app_env).strip().lower()

    @property
    def is_production(self) -> bool:
        return self.environment_name not in NON_PRODUCTION_ENVS

    @property
    def email_frontend_base_url(self) -> str:
        if self.frontend_url:
            return self.frontend_url
        if self.cors_origins:
            return self.cors_origins[0]
        return "http://localhost:3000"

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_database_url(cls, value: str) -> str:
        return re.sub(r"^(?:postgres|postgresql)://", "postgresql+psycopg://", value.strip())

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        if isinstance(value, str):
            raw = value.strip()
            value = json.loads(raw) if raw.startswith("[") else raw.split(",")
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValueError("CORS_ORIGINS deve ser uma lista de origens.")
        return [origin for item in value if (origin := item.strip().rstrip("/"))]

    @field_validator("cookie_domain", mode="before")
    @classmethod
    def _normalize_cookie_domain(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator(
        "mercadopago_env",
        "shipping_provider",
        "melhor_envio_env",
        "email_provider",
        mode="before",
    )
    @classmethod
    def _normalize_lowercase_enums(cls, value: str) -> str:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("email_from", mode="before")
    @classmethod
    def _validate_email_from(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("EMAIL_FROM deve ser uma string ASCII válida.")
        normalized = value.strip()
        if not normalized:
            return None
        if (
            not normalized.isascii()
            or not normalized.isprintable()
            or "\r" in normalized
            or "\n" in normalized
        ):
            raise ValueError("EMAIL_FROM deve conter apenas caracteres ASCII imprimíveis.")
        addresses = getaddresses([normalized])
        if len(addresses) != 1:
            raise ValueError("EMAIL_FROM deve conter exatamente um endereço de e-mail.")
        _display_name, addr = parseaddr(normalized)
        if not addr or not re.fullmatch(
            r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",
            addr,
        ):
            raise ValueError(
                "EMAIL_FROM deve ter formato válido (ex.: 'Loja <no-reply@dominio.com.br>')."
            )
        return normalized

    @field_validator("melhor_envio_origin_cep", mode="before")
    @classmethod
    def _normalize_melhor_envio_origin_cep(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().replace("-", "")
        return normalized or None

    @field_validator("melhor_envio_user_agent", mode="before")
    @classmethod
    def _normalize_melhor_envio_user_agent(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.isascii() or not value.isprintable():
            raise ValueError("MELHOR_ENVIO_USER_AGENT deve conter apenas ASCII imprimível.")
        normalized = value.strip()
        return normalized or None

    @field_validator("melhor_envio_allowed_services", mode="before")
    @classmethod
    def _parse_melhor_envio_allowed_services(
        cls, value: str | list[str | int] | None
    ) -> list[str]:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            raw = value.strip()
            parsed = json.loads(raw) if raw.startswith("[") else raw.split(",")
        elif isinstance(value, list):
            parsed = value
        else:
            raise ValueError("MELHOR_ENVIO_ALLOWED_SERVICES deve ser uma lista de IDs.")
        if not isinstance(parsed, list) or not parsed:
            raise ValueError("MELHOR_ENVIO_ALLOWED_SERVICES exige ao menos um ID.")
        result: list[str] = []
        for item in parsed:
            if isinstance(item, bool) or not isinstance(item, (str, int)):
                raise ValueError("MELHOR_ENVIO_ALLOWED_SERVICES deve conter apenas IDs válidos.")
            service_id = str(item).strip()
            if not re.fullmatch(r"[1-9][0-9]{0,63}", service_id):
                raise ValueError("MELHOR_ENVIO_ALLOWED_SERVICES exige IDs inteiros positivos.")
            result.append(service_id)
        return result

    @field_validator("frontend_url", "backend_public_url", mode="before")
    @classmethod
    def _normalize_public_urls(cls, value: str | None) -> str:
        return (value or "").strip().rstrip("/")

    @model_validator(mode="after")
    def _validate_security(self) -> "Settings":
        if self.cookie_samesite == "none" and not self.cookie_secure:
            raise ValueError("COOKIE_SAMESITE=none exige COOKIE_SECURE=true.")

        errors: list[str] = []
        if self.shipping_provider == "melhorenvio":
            if (
                self.is_production
                and self.environment_name != "staging"
                and self.melhor_envio_env != "production"
            ):
                errors.append("MELHOR_ENVIO_ENV deve ser 'production' em produção.")
            me_token = self.melhor_envio_token
            if me_token is None or not me_token.get_secret_value().strip():
                errors.append("MELHOR_ENVIO_TOKEN é obrigatório para Melhor Envio.")
            if not self.melhor_envio_origin_cep or not re.fullmatch(
                r"\d{8}", self.melhor_envio_origin_cep
            ):
                errors.append(
                    "MELHOR_ENVIO_ORIGIN_CEP é obrigatório e deve conter 8 dígitos numéricos."
                )
            if not self.melhor_envio_user_agent:
                errors.append("MELHOR_ENVIO_USER_AGENT é obrigatório para Melhor Envio.")
        if self.payment_provider == "mercadopago":
            token = self.mercadopago_access_token
            if token is None or not token.get_secret_value().strip():
                errors.append("MERCADOPAGO_ACCESS_TOKEN é obrigatório para Mercado Pago.")
            webhook_secret = self.payment_webhook_secret.get_secret_value().strip()
            if not webhook_secret or webhook_secret == DEFAULT_MOCK_WEBHOOK_SECRET:
                errors.append("PAYMENT_WEBHOOK_SECRET deve ser a assinatura secreta do painel do Mercado Pago.")
        if self.mercadopago_env == "production" and not self._has_public_backend_url():
            errors.append("BACKEND_PUBLIC_URL deve ser uma URL HTTPS válida para Mercado Pago em produção.")
        if self.email_provider == "resend":
            resend_key = self.resend_api_key
            if resend_key is None or not resend_key.get_secret_value().strip():
                errors.append("RESEND_API_KEY é obrigatório quando EMAIL_PROVIDER='resend'.")
            if not self.email_from:
                errors.append("EMAIL_FROM é obrigatório quando EMAIL_PROVIDER='resend'.")
        if self.is_production:
            errors.extend(
                _validate_production_secret(
                    "JWT_SECRET_KEY",
                    self.jwt_secret_key.get_secret_value(),
                    min_length=MIN_JWT_SECRET_LENGTH,
                )
            )
            errors.extend(
                _validate_production_secret(
                    "PAYMENT_WEBHOOK_SECRET",
                    self.payment_webhook_secret.get_secret_value(),
                    min_length=MIN_WEBHOOK_SECRET_LENGTH,
                )
            )
            if not self.cookie_secure:
                errors.append("COOKIE_SECURE deve ser true em staging/produção.")
            if not self.cors_origins or "*" in self.cors_origins:
                errors.append("CORS_ORIGINS exige origens explícitas em staging/produção.")

        if self.is_production and self.environment_name != "staging":
            if self.email_provider != "resend":
                errors.append("EMAIL_PROVIDER deve ser 'resend' em produção.")
            if not self._valid_frontend_url():
                errors.append("FRONTEND_URL deve ser uma URL HTTPS explícita sem credenciais, query ou fragmento.")
            if self.payment_provider == "mock":
                errors.append("PAYMENT_PROVIDER não pode ser 'mock' em produção.")
            if self.invoice_provider == "mock":
                errors.append("INVOICE_PROVIDER não pode ser 'mock' em produção.")
            if self.storage_backend != "r2":
                errors.append("STORAGE_BACKEND deve ser 'r2' em produção.")

        if self.storage_backend == "r2":
            r2_secret = (
                self.r2_secret_access_key.get_secret_value().strip()
                if self.r2_secret_access_key is not None
                else ""
            )
            missing_r2 = [
                env_name
                for env_name, val in (
                    ("R2_PUBLIC_BUCKET_NAME", self.r2_public_bucket_name.strip()),
                    ("R2_PRIVATE_BUCKET_NAME", self.r2_private_bucket_name.strip()),
                    ("R2_ACCESS_KEY_ID", self.r2_access_key_id.strip()),
                    ("R2_SECRET_ACCESS_KEY", r2_secret),
                    ("R2_PUBLIC_BASE_URL", self.r2_public_base_url.strip()),
                )
                if not val
            ]
            if not (self.r2_endpoint_url.strip() or self.r2_account_id.strip()):
                missing_r2.append("R2_ENDPOINT_URL ou R2_ACCOUNT_ID")
            if missing_r2:
                errors.append(
                    "Configuração obrigatória do Cloudflare R2 ausente: " + ", ".join(missing_r2)
                )
            else:
                self.r2_endpoint_url = self.r2_endpoint_url.strip().rstrip("/") or (
                    f"https://{self.r2_account_id.strip()}.r2.cloudflarestorage.com"
                )
                self.r2_public_bucket_name = self.r2_public_bucket_name.strip()
                self.r2_private_bucket_name = self.r2_private_bucket_name.strip()
                if self.r2_public_bucket_name == self.r2_private_bucket_name:
                    errors.append("R2_PUBLIC_BUCKET_NAME e R2_PRIVATE_BUCKET_NAME devem ser distintos.")
                base = urlsplit(self.r2_public_base_url.strip())
                schemes = {"https"} if self.is_production else {"http", "https"}
                if (
                    base.scheme not in schemes
                    or not base.hostname
                    or base.username is not None
                    or base.query
                    or base.fragment
                ):
                    errors.append(
                        "R2_PUBLIC_BASE_URL deve ser uma URL pública válida (HTTPS em staging/produção)."
                    )
                else:
                    path = re.sub(r"/+", "/", base.path).rstrip("/")
                    self.r2_public_base_url = urlunsplit((base.scheme, base.netloc, path, "", ""))

        if errors:
            raise ValueError(
                f"Configuração inválida para ENVIRONMENT={self.environment_name!r}: " + " | ".join(errors)
            )
        return self

    @model_validator(mode="wrap")
    @classmethod
    def _hide_settings_inputs(
        cls, data: object, handler: ModelWrapValidatorHandler["Settings"]
    ) -> "Settings":
        # Erros de modelo incluem o dicionário bruto anterior à conversão para SecretStr.
        try:
            return handler(data)
        except ValidationError as exc:
            raise ValidationError.from_exception_data(
                cls.__name__, exc.errors(include_input=False, include_url=False), hide_input=True
            ) from None

    def _valid_frontend_url(self) -> bool:
        try:
            url = urlsplit(self.frontend_url)
            return (
                url.scheme == "https" and bool(url.hostname) and url.port != 0
                and url.username is None
                and self.frontend_url.isprintable()
                and not any(c.isspace() or c in "?#\\" for c in self.frontend_url)
            )
        except ValueError:
            return False

    def _has_public_backend_url(self) -> bool:
        try:
            url = urlsplit(self.backend_public_url)
            return (
                url.scheme == "https"
                and bool(url.hostname)
                and url.port != 0
                and url.username is None
                and not url.query
                and not url.fragment
            )
        except ValueError:
            return False


settings = Settings()
