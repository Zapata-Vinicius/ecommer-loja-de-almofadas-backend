"""Regras de negócio de Gestão de Equipe Administrativa (Etapa 7C-1)."""

from datetime import UTC, datetime
from typing import Any
import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.models.user import User, UserRole
from app.schemas.admin_team import (
    TeamMemberCreate,
    TeamMemberResetPasswordRequest,
    TeamMemberUpdate,
)
from app.services.password_reset import revoke_password_reset_tokens

USER_EMAIL_UNIQUE_CONSTRAINTS = frozenset(
    {"ix_users_email", "uq_users_normalized_email"}
)


def _error(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **extra},
    )


def _get_admin_for_update_or_404(db: Session, user_id: uuid.UUID) -> User:
    target = db.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if target is None or target.role != UserRole.ADMIN:
        raise _error(
            status.HTTP_404_NOT_FOUND,
            "team_member_not_found",
            "Team member not found",
        )
    return target


def list_team_members(db: Session) -> list[User]:
    return list(
        db.scalars(
            select(User)
            .where(User.role == UserRole.ADMIN)
            .order_by(
                User.is_primary_admin.desc(),
                User.created_at.asc(),
                User.id.asc(),
            )
        ).all()
    )


def create_team_member(db: Session, *, payload: TeamMemberCreate) -> User:
    normalized_email = str(payload.email).strip().lower()
    existing = db.scalar(
        select(User.id).where(func.lower(func.btrim(User.email)) == normalized_email)
    )
    if existing is not None:
        raise _error(
            status.HTTP_409_CONFLICT,
            "email_already_exists",
            "Email already exists",
        )

    member = User(
        name=payload.name,
        email=normalized_email,
        password_hash=hash_password(payload.password),
        cpf_cnpj=None,
        phone=None,
        role=UserRole.ADMIN,
        email_verified_at=datetime.now(UTC),
        is_active=True,
        is_primary_admin=False,
        token_version=1,
    )
    db.add(member)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        constraint_name = getattr(getattr(exc.orig, "diag", None), "constraint_name", "")
        if constraint_name in USER_EMAIL_UNIQUE_CONSTRAINTS:
            raise _error(
                status.HTTP_409_CONFLICT,
                "email_already_exists",
                "Email already exists",
            ) from exc
        raise
    db.refresh(member)
    return member


def update_team_member(
    db: Session,
    *,
    user_id: uuid.UUID,
    payload: TeamMemberUpdate,
    current_user: User,
) -> User:
    target = _get_admin_for_update_or_404(db, user_id)

    if payload.is_active is False and (
        target.id == current_user.id or target.is_primary_admin
    ):
        raise _error(
            status.HTTP_400_BAD_REQUEST,
            "cannot_deactivate_primary_admin",
            "Cannot deactivate primary admin or own account",
        )

    values: dict[str, Any] = {}
    if payload.name is not None and payload.name != target.name:
        values["name"] = payload.name

    if payload.is_active is not None:
        if payload.is_active is False and target.is_active:
            values["is_active"] = False
            values["token_version"] = User.token_version + 1
        elif payload.is_active is True and not target.is_active:
            values["is_active"] = True

    if values:
        now = datetime.now(UTC)
        values["updated_at"] = now
        if values.get("is_active") is False:
            revoke_password_reset_tokens(db, user_id=target.id, now=now)
        db.execute(
            update(User)
            .where(User.id == target.id)
            .values(**values)
        )
        db.commit()
        db.refresh(target)

    return target


def reset_team_member_password(
    db: Session,
    *,
    user_id: uuid.UUID,
    payload: TeamMemberResetPasswordRequest,
    current_user: User,
) -> User:
    target = _get_admin_for_update_or_404(db, user_id)

    if target.id == current_user.id or target.is_primary_admin:
        raise _error(
            status.HTTP_400_BAD_REQUEST,
            "cannot_reset_primary_admin_password",
            "Use /auth/change-password to change the primary admin password",
        )

    now = datetime.now(UTC)
    db.execute(
        update(User)
        .where(User.id == target.id)
        .values(
            password_hash=hash_password(payload.new_password),
            token_version=User.token_version + 1,
            password_changed_at=now,
            updated_at=now,
        )
    )
    revoke_password_reset_tokens(db, user_id=target.id, now=now)
    db.commit()
    db.refresh(target)
    return target
