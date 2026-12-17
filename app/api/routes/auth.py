from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.security import (
    clear_auth_cookie,
    create_access_token,
    hash_password,
    set_auth_cookie,
    verify_password,
)
from app.db.session import get_db
from app.models.user import User, UserRole
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    UserPublic,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=UserPublic,
    status_code=status.HTTP_201_CREATED,
)
def register(
    payload: RegisterRequest,
    db: Session = Depends(get_db),
) -> User:
    normalized_email = payload.email.strip().lower()
    existing = db.scalar(select(User).where(func.lower(func.btrim(User.email)) == normalized_email))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    if db.scalar(select(User.id).where(func.regexp_replace(User.cpf_cnpj, '[^0-9]', '', 'g') == payload.cpf_cnpj)):
        raise HTTPException(status_code=409, detail="CPF or CNPJ already registered")

    user = User(
        name=payload.name.strip(),
        email=normalized_email,
        password_hash=hash_password(payload.password),
        cpf_cnpj=payload.cpf_cnpj.strip(),
        phone=payload.phone.strip(),
        role=UserRole.CUSTOMER,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", "")
        if constraint in ("ix_users_email", "uq_users_normalized_email"):
            raise HTTPException(status_code=409, detail="Email already registered") from exc
        if constraint == "uq_users_normalized_document":
            raise HTTPException(status_code=409, detail="CPF or CNPJ already registered") from exc
        raise
    db.refresh(user)
    return user


@router.post("/login", response_model=UserPublic)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> User:
    normalized_email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == normalized_email))
    if (
        user is None
        or not verify_password(payload.password, user.password_hash)
        or not user.is_active
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    token = create_access_token(
        user_id=user.id,
        role=user.role.value,
        token_version=user.token_version,
    )
    set_auth_cookie(response, token)
    return user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response) -> Response:
    clear_auth_cookie(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me", response_model=UserPublic)
def read_me(current_user: User = Depends(get_current_user)) -> User:
    return current_user


@router.post("/change-password", response_model=UserPublic)
def change_password(
    payload: ChangePasswordRequest,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> UserPublic:
    expected_token_version = current_user.token_version
    user_id = current_user.id
    user_role = current_user.role.value
    public_user = UserPublic.model_validate(current_user)

    fresh_row = db.execute(
        select(User.password_hash, User.is_active, User.token_version)
        .where(User.id == user_id)
        .with_for_update()
    ).first()
    if (
        fresh_row is None
        or fresh_row.is_active is not True
        or fresh_row.token_version != expected_token_version
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked authentication token",
        )

    if not verify_password(payload.current_password, fresh_row.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "invalid_current_password",
                "message": "Current password is incorrect",
            },
        )
    if payload.new_password == payload.current_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "same_password",
                "message": "New password must be different from current password",
            },
        )

    new_token_version = db.scalar(
        update(User)
        .where(
            User.id == user_id,
            User.is_active.is_(True),
            User.token_version == expected_token_version,
        )
        .values(
            password_hash=hash_password(payload.new_password),
            token_version=User.token_version + 1,
            updated_at=datetime.now(UTC),
        )
        .returning(User.token_version)
    )
    if new_token_version is None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked authentication token",
        )

    db.commit()

    token = create_access_token(
        user_id=user_id,
        role=user_role,
        token_version=new_token_version,
    )
    set_auth_cookie(response, token)
    return public_user
