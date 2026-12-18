import logging
import uuid

from app.core.config import settings
from app.services.email.base import EmailMessage, EmailSendResult

logger = logging.getLogger(__name__)


class ConsoleEmailProvider:
    """Provedor local/testes que apenas registra os metadados e o link no log."""

    provider_name = "console"

    def send(self, message: EmailMessage) -> EmailSendResult:
        message_id = f"console-{uuid.uuid4().hex}"
        logger.info(
            "Console email delivery template=%s to=%s subject=%r link=%s idempotency_key=%s",
            message.template_name,
            message.to,
            message.subject,
            message.action_url if not settings.is_production else "[REDACTED]",
            message.idempotency_key,
        )
        return EmailSendResult(
            provider=self.provider_name,
            provider_message_id=message_id,
        )
