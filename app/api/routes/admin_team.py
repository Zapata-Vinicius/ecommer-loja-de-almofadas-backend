import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_primary_admin
from app.db.session import get_db
from app.models.user import User
from app.schemas.admin_team import (
    TeamMemberCreate,
    TeamMemberResetPasswordRequest,
    TeamMemberResponse,
    TeamMemberUpdate,
)
from app.services import admin_team_service

router = APIRouter(
    prefix="/admin/team",
    tags=["admin-team"],
    dependencies=[Depends(require_primary_admin)],
)


@router.get("", response_model=list[TeamMemberResponse])
def list_team_members(
    db: Session = Depends(get_db),
    _primary_admin: User = Depends(require_primary_admin),
) -> list[User]:
    return admin_team_service.list_team_members(db)


@router.post(
    "",
    response_model=TeamMemberResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_team_member(
    payload: TeamMemberCreate,
    db: Session = Depends(get_db),
    _primary_admin: User = Depends(require_primary_admin),
) -> User:
    return admin_team_service.create_team_member(db, payload=payload)


@router.patch("/{user_id}", response_model=TeamMemberResponse)
def update_team_member(
    user_id: uuid.UUID,
    payload: TeamMemberUpdate,
    db: Session = Depends(get_db),
    primary_admin: User = Depends(require_primary_admin),
) -> User:
    return admin_team_service.update_team_member(
        db,
        user_id=user_id,
        payload=payload,
        current_user=primary_admin,
    )


@router.post("/{user_id}/reset-password", response_model=TeamMemberResponse)
def reset_team_member_password(
    user_id: uuid.UUID,
    payload: TeamMemberResetPasswordRequest,
    db: Session = Depends(get_db),
    primary_admin: User = Depends(require_primary_admin),
) -> User:
    return admin_team_service.reset_team_member_password(
        db,
        user_id=user_id,
        payload=payload,
        current_user=primary_admin,
    )
