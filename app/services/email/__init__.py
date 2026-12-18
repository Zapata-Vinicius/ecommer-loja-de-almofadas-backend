from app.core.config import Settings, settings
from app.services.email.base import (
    EmailMessage,
    EmailProvider,
    EmailProviderError,
    EmailSendResult,
    sanitize_error_message,
)
from app.services.email.console import ConsoleEmailProvider
from app.services.email.resend import ResendEmailProvider


def get_email_provider(app_settings: Settings | None = None) -> EmailProvider:
    cfg = app_settings or settings
    if cfg.email_provider == "console":
        return ConsoleEmailProvider()
    if cfg.email_provider == "resend":
        api_key = (
            cfg.resend_api_key.get_secret_value().strip()
            if cfg.resend_api_key is not None
            else ""
        )
        if not api_key or not cfg.email_from:
            raise EmailProviderError("Resend email provider is not properly configured")
        return ResendEmailProvider(
            api_key=api_key,
            email_from=cfg.email_from,
        )
    raise EmailProviderError(f"Unsupported EMAIL_PROVIDER: {cfg.email_provider!r}")


def get_email_provider_dep() -> EmailProvider:
    """Dependência FastAPI sem expor Settings no OpenAPI."""
    return get_email_provider()


__all__ = [
    "ConsoleEmailProvider",
    "EmailMessage",
    "EmailProvider",
    "EmailProviderError",
    "EmailSendResult",
    "ResendEmailProvider",
    "get_email_provider",
    "get_email_provider_dep",
    "sanitize_error_message",
]
