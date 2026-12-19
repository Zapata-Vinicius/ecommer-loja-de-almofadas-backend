from datetime import datetime
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.email import PasswordResetToken


def revoke_password_reset_tokens(db: Session, *, user_id: UUID, now: datetime) -> None:
    """Revoga os links na transação que já detém o lock do usuário."""
    db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user_id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
