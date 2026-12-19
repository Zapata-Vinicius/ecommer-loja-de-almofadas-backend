from collections import deque
from datetime import UTC, datetime, timedelta
import math
import threading
import time

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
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
from app.models.email import (
    EmailDeliveryStatus,
    EmailVerificationToken,
    PasswordResetToken,
)
from app.models.user import User, UserRole
from app.schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    RegisterRequest,
    ResendVerificationResponse,
    ResetPasswordRequest,
    ResetPasswordResponse,
    UserPublic,
    VerifyEmailRequest,
    VerifyEmailResponse,
)
from app.services import email_service
from app.services.email import EmailProvider, get_email_provider_dep
from app.services.password_reset import revoke_password_reset_tokens

router = APIRouter(prefix="/auth", tags=["auth"])

RESEND_WINDOW_SECONDS = 900.0  # 15 minutos
RESEND_MAX_PER_USER = 3
RESEND_MAX_PER_IP = 6

VERIFY_MAX_PER_IP = 30

PASSWORD_RESET_WINDOW_SECONDS = 900.0  # 15 minutos
FORGOT_PASSWORD_MAX_PER_IP = 6
RESET_PASSWORD_MAX_PER_IP = 30
PASSWORD_RESET_EMAIL_THROTTLE_SECONDS = 60.0

FORGOT_PASSWORD_GENERIC_DETAIL = (
    "Se existir uma conta com este e-mail, enviaremos as instruções de redefinição."
)

_rate_lock = threading.Lock()
_hits: dict[tuple[str, str], deque[float]] = {}
_next_cleanup = 0.0


def clear_verification_rate_limits() -> None:
    with _rate_lock:
        _hits.clear()


def _check_rate_limit(
    *limits: tuple[str, str, int],
    code: str = "verification_email_rate_limited",
    message: str = "Too many verification requests. Please try again later.",
    window_seconds: float = RESEND_WINDOW_SECONDS,
) -> None:
    global _next_cleanup
    with _rate_lock:
        now = time.monotonic()
        cutoff = now - window_seconds
        cleanup_cutoff = now - max(RESEND_WINDOW_SECONDS, PASSWORD_RESET_WINDOW_SECONDS, window_seconds)
        if now >= _next_cleanup:
            for key, bucket in list(_hits.items()):
                if not bucket or bucket[-1] <= cleanup_cutoff:
                    del _hits[key]
            _next_cleanup = now + 60

        buckets = []
        waits = []
        for scope, key, limit in limits:
            bucket = _hits.setdefault((scope, key), deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                waits.append(bucket[0] - cutoff)
            buckets.append(bucket)
        if waits:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": code,
                    "message": message,
                },
                headers={"Retry-After": str(max(1, math.ceil(max(waits))))},
            )
        for bucket in buckets:
            bucket.append(now)


@router.post(
    "/register",
    response_model=UserPublic,
    status_code=status.HTTP_201_CREATED,
)
def register(
    payload: RegisterRequest,
    db: Session = Depends(get_db),
    email_provider: EmailProvider = Depends(get_email_provider_dep),
) -> UserPublic:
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
        email_verified_at=None,
    )
    db.add(user)
    try:
        db.flush()
        email_job, _token = email_service.create_verification_token_and_enqueue(
            db,
            user=user,
            provider_name=email_provider.provider_name,
        )
        public_user = UserPublic.model_validate(user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", "")
        if constraint in ("ix_users_email", "uq_users_normalized_email"):
            raise HTTPException(status_code=409, detail="Email already registered") from exc
        if constraint == "uq_users_normalized_document":
            raise HTTPException(status_code=409, detail="CPF or CNPJ already registered") from exc
        raise
    # Envio fora da transação do banco; falha de e-mail não falha o cadastro.
    email_service.dispatch_email_job(email_job, provider=email_provider)
    return public_user


@router.post("/verify-email", response_model=VerifyEmailResponse)
def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> VerifyEmailResponse:
    client_ip = request.client.host if request.client else "unknown"
    _check_rate_limit(("verify-ip", client_ip, VERIFY_MAX_PER_IP))
    token_hash = email_service.hash_verification_token(payload.token.strip())
    # A consulta encontra o dono, mas só trava o usuário. Releia o token após o lock.
    user = db.scalar(
        select(User).join(EmailVerificationToken, EmailVerificationToken.user_id == User.id)
        .where(EmailVerificationToken.token_hash == token_hash)
        .with_for_update(of=User)
        .execution_options(populate_existing=True)
    )
    token_record = None
    if user and user.is_active and user.email_verified_at is None:
        token_record = db.scalar(
            select(EmailVerificationToken).where(
                EmailVerificationToken.user_id == user.id,
                EmailVerificationToken.token_hash == token_hash,
                EmailVerificationToken.active.is_(True),
                EmailVerificationToken.used_at.is_(None),
            ).with_for_update()
        )
    now = datetime.now(UTC)
    if user is None or token_record is None or token_record.expires_at <= now:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "invalid_or_expired_verification_token",
                "message": "Invalid or expired verification token",
            },
        )

    token_record.used_at = now
    token_record.active = False
    user.email_verified_at = now
    verified_at = user.email_verified_at

    # Invalida quaisquer outros tokens pendentes do mesmo usuário.
    db.execute(
        update(EmailVerificationToken)
        .where(
            EmailVerificationToken.user_id == user.id,
            EmailVerificationToken.id != token_record.id,
            EmailVerificationToken.used_at.is_(None),
        )
        .values(used_at=now, active=False)
    )
    db.commit()
    return VerifyEmailResponse(verified=True, email_verified_at=verified_at)


@router.post("/resend-verification", response_model=ResendVerificationResponse)
def resend_verification(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    email_provider: EmailProvider = Depends(get_email_provider_dep),
) -> ResendVerificationResponse:
    locked_user = db.scalar(
        select(User).where(
            User.id == current_user.id,
            User.is_active.is_(True),
            User.token_version == current_user.token_version,
        ).with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_user is None:
        raise HTTPException(status_code=401, detail="Invalid or revoked authentication token")
    if locked_user.email_verified_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "email_already_verified",
                "message": "Email address is already verified",
            },
        )

    client_ip = request.client.host if request.client and request.client.host else "unknown"
    _check_rate_limit(
        ("resend-user", str(locked_user.id), RESEND_MAX_PER_USER),
        ("resend-ip", client_ip, RESEND_MAX_PER_IP),
    )

    email_job, _token = email_service.create_verification_token_and_enqueue(
        db,
        user=locked_user,
        provider_name=email_provider.provider_name,
    )
    db.commit()

    result = email_service.dispatch_email_job(email_job, provider=email_provider)
    if result != EmailDeliveryStatus.SENT:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "email_provider_unavailable",
                "message": "Verification email could not be sent. Please try again later.",
            },
        )
    return ResendVerificationResponse(
        sent=True,
        detail="Verification email queued for delivery",
    )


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

    now = datetime.now(UTC)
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
            password_changed_at=now,
            updated_at=now,
        )
        .returning(User.token_version)
    )
    if new_token_version is None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked authentication token",
        )

    revoke_password_reset_tokens(db, user_id=user_id, now=now)
    db.commit()

    token = create_access_token(
        user_id=user_id,
        role=user_role,
        token_version=new_token_version,
    )
    set_auth_cookie(response, token)
    return public_user


@router.post("/forgot-password", response_model=ForgotPasswordResponse)
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    email_provider: EmailProvider = Depends(get_email_provider_dep),
) -> ForgotPasswordResponse:
    client_ip = request.client.host if request.client and request.client.host else "unknown"
    _check_rate_limit(
        ("forgot-password-ip", client_ip, FORGOT_PASSWORD_MAX_PER_IP),
        code="password_reset_rate_limited",
        message="Too many password reset requests. Please try again later.",
        window_seconds=PASSWORD_RESET_WINDOW_SECONDS,
    )

    normalized_email = payload.email.strip().lower()
    user = db.scalar(
        select(User)
        .where(func.lower(func.btrim(User.email)) == normalized_email)
        .with_for_update()
    )
    if user is None or not user.is_active:
        db.rollback()
        return ForgotPasswordResponse(detail=FORGOT_PASSWORD_GENERIC_DETAIL)

    now = datetime.now(UTC)
    if PASSWORD_RESET_EMAIL_THROTTLE_SECONDS > 0:
        throttle_cutoff = now - timedelta(seconds=PASSWORD_RESET_EMAIL_THROTTLE_SECONDS)
        recent_token_id = db.scalar(
            select(PasswordResetToken.id)
            .where(
                PasswordResetToken.user_id == user.id,
                PasswordResetToken.used_at.is_(None),
                PasswordResetToken.created_at >= throttle_cutoff,
            )
            .limit(1)
        )
        if recent_token_id is not None:
            db.rollback()
            return ForgotPasswordResponse(detail=FORGOT_PASSWORD_GENERIC_DETAIL)

    email_job, _token = email_service.create_password_reset_token_and_enqueue(
        db,
        user=user,
        provider_name=email_provider.provider_name,
    )
    db.commit()

    background_tasks.add_task(email_service.dispatch_email_job, email_job, provider=email_provider)
    return ForgotPasswordResponse(detail=FORGOT_PASSWORD_GENERIC_DETAIL)


@router.post("/reset-password", response_model=ResetPasswordResponse)
def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> ResetPasswordResponse:
    client_ip = request.client.host if request.client and request.client.host else "unknown"
    _check_rate_limit(
        ("reset-password-ip", client_ip, RESET_PASSWORD_MAX_PER_IP),
        code="password_reset_rate_limited",
        message="Too many password reset requests. Please try again later.",
        window_seconds=PASSWORD_RESET_WINDOW_SECONDS,
    )

    token_hash = email_service.hash_verification_token(payload.token.strip())
    # Lock na ordem User -> PasswordResetToken
    user = db.scalar(
        select(User)
        .join(PasswordResetToken, PasswordResetToken.user_id == User.id)
        .where(PasswordResetToken.token_hash == token_hash)
        .with_for_update(of=User)
        .execution_options(populate_existing=True)
    )
    token_record = None
    if user and user.is_active:
        token_record = db.scalar(
            select(PasswordResetToken)
            .where(
                PasswordResetToken.user_id == user.id,
                PasswordResetToken.token_hash == token_hash,
                PasswordResetToken.used_at.is_(None),
            )
            .with_for_update()
        )
    now = datetime.now(UTC)
    if user is None or token_record is None or token_record.expires_at <= now:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "invalid_or_expired_reset_token",
                "message": "Invalid or expired password reset token",
            },
        )

    user.password_hash = hash_password(payload.new_password)
    user.password_changed_at = now
    user.token_version = user.token_version + 1
    user.updated_at = now
    if user.email_verified_at is None:
        user.email_verified_at = now
    revoke_password_reset_tokens(db, user_id=user.id, now=now)
    db.commit()
    clear_auth_cookie(response)
    return ResetPasswordResponse(
        reset=True,
        detail="Senha redefinida com sucesso.",
    )
