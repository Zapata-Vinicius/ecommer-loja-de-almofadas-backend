"""Orquestração transacional e idempotente de e-mails (Etapa 11).

Regra crítica:
1. Grava `email_deliveries` como `PENDING` dentro da transação de negócio
   (ignorando duplicata de `idempotency_key` via ON CONFLICT DO NOTHING).
2. O chamador executa `db.commit()` encerrando a transação no PostgreSQL.
3. Somente após o commit o HTTP ao provedor é executado, e o status
   (`SENT`/`FAILED`) é atualizado em uma sessão curta separada.
4. Falha no envio nunca pode derrubar cadastro, webhook nem expedição.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import logging
import secrets
from urllib.parse import quote
import uuid

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.email import (
    EmailDelivery,
    EmailDeliveryStatus,
    EmailVerificationToken,
    PasswordResetToken,
)
from app.models.order import FulfillmentStatus, Order
from app.models.user import User
from app.services.email import (
    EmailMessage,
    EmailProvider,
    EmailProviderError,
    get_email_provider,
    sanitize_error_message,
)
from app.services.email.templates import (
    OrderEmailSnapshot,
    OrderItemEmailSnapshot,
    render_account_verification_email,
    render_order_paid_email,
    render_order_refunded_email,
    render_order_shipped_email,
    render_password_reset_email,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingEmailJob:
    delivery_id: uuid.UUID
    attempt: int
    template: str
    recipient: str
    key: str
    payload: dict
    event_at: datetime
    verification_url: str | None = None
    reset_url: str | None = None


def hash_verification_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def build_verification_url(raw_token: str) -> str:
    base = settings.email_frontend_base_url.rstrip("/")
    return f"{base}/verify-email?token={quote(raw_token, safe='')}"


def build_password_reset_url(raw_token: str) -> str:
    base = settings.email_frontend_base_url.rstrip("/")
    return f"{base}/reset-password#token={quote(raw_token, safe='')}"


def build_order_url(order_id: uuid.UUID) -> str:
    base = settings.email_frontend_base_url.rstrip("/")
    return f"{base}/pedidos/{order_id}"


def build_order_snapshot(order: Order) -> OrderEmailSnapshot:
    short_code = str(order.id).split("-", 1)[0].upper()
    items = tuple(
        OrderItemEmailSnapshot(
            product_name=item.product_name_snapshot,
            sku=item.sku_snapshot,
            quantity=item.quantity,
            unit_price_cents=item.unit_price_cents,
        )
        for item in order.items
    )
    return OrderEmailSnapshot(
        order_id=str(order.id),
        short_code=short_code,
        customer_name=order.user.name,
        customer_email=order.user.email,
        subtotal_cents=order.subtotal_cents,
        shipping_cents=order.shipping_cents,
        total_cents=order.total_cents,
        created_at=order.created_at or datetime.now(UTC),
        paid_at=order.paid_at,
        shipping_carrier=order.shipping_carrier,
        shipping_service_name=order.shipping_service_name,
        items=items,
        needs_review=order.fulfillment_status == FulfillmentStatus.ERROR,
    )


def _enqueue(
    db: Session, *, user: User, template: str, key: str, payload: dict,
    provider_name: str | None, order_id: uuid.UUID | None = None,
    event_at: datetime | None = None, verification_url: str | None = None,
    reset_url: str | None = None,
) -> PendingEmailJob | None:
    now = datetime.now(UTC)
    event_at = event_at or now
    delivery_id = db.scalar(
        pg_insert(EmailDelivery)
        .values(
            idempotency_key=key, provider_idempotency_key=key,
            template_name=template, recipient_email=user.email, subject="",
            order_id=order_id, user_id=user.id, payload=payload,
            provider=provider_name or settings.email_provider,
            status=EmailDeliveryStatus.PENDING, attempts=1,
            event_occurred_at=event_at, last_attempt_at=now,
        )
        .on_conflict_do_nothing(index_elements=[EmailDelivery.idempotency_key])
        .returning(EmailDelivery.id)
    )
    if delivery_id is None:
        return None
    return PendingEmailJob(
        delivery_id, 1, template, user.email, key, payload, event_at,
        verification_url=verification_url, reset_url=reset_url,
    )


def create_verification_token_and_enqueue(
    db: Session, *, user: User, provider_name: str | None = None,
) -> tuple[PendingEmailJob | None, EmailVerificationToken]:
    raw_token = secrets.token_urlsafe(32)
    hours = settings.email_verification_expire_hours
    issued_at = datetime.now(UTC)
    token = EmailVerificationToken(
        created_at=issued_at,
        user_id=user.id, token_hash=hash_verification_token(raw_token),
        expires_at=issued_at + timedelta(hours=hours),
    )
    db.add(token)
    db.flush()
    # A URL completa existe apenas na memória até a chamada ao provedor.
    job = _enqueue(
        db, user=user, template="account_verification", key=f"email_verification:{token.id}",
        payload={"token_id": str(token.id), "user_name": user.name, "expire_hours": hours},
        provider_name=provider_name, verification_url=build_verification_url(raw_token),
    )
    return job, token


def create_password_reset_token_and_enqueue(
    db: Session, *, user: User, provider_name: str | None = None,
) -> tuple[PendingEmailJob | None, PasswordResetToken]:
    raw_token = secrets.token_urlsafe(32)
    minutes = settings.password_reset_expire_minutes
    issued_at = datetime.now(UTC)
    token = PasswordResetToken(
        created_at=issued_at,
        user_id=user.id,
        token_hash=hash_verification_token(raw_token),
        expires_at=issued_at + timedelta(minutes=minutes),
    )
    db.add(token)
    db.flush()
    # A URL completa existe apenas na memória até a chamada ao provedor.
    job = _enqueue(
        db,
        user=user,
        template="password_reset",
        key=f"password_reset:{token.id}",
        payload={"token_id": str(token.id), "user_name": user.name, "expire_minutes": minutes},
        provider_name=provider_name,
        reset_url=build_password_reset_url(raw_token),
    )
    return job, token


def _enqueue_order(
    db: Session, order: Order, template: str, provider_name: str | None,
    *, event_at: datetime | None = None, tracking_code: str | None = None,
    tracking_carrier: str | None = None,
) -> PendingEmailJob | None:
    snapshot = asdict(build_order_snapshot(order))
    snapshot["created_at"] = snapshot["created_at"].isoformat()
    snapshot["paid_at"] = order.paid_at.isoformat() if order.paid_at else None
    key = f"{template}:{order.id}"
    payload = {"order": snapshot, "order_url": build_order_url(order.id)}
    if tracking_code:
        key += f":{tracking_code}"
        payload.update(tracking_code=tracking_code, tracking_carrier=tracking_carrier)
    return _enqueue(
        db, user=order.user, order_id=order.id, template=template, key=key,
        payload=payload, event_at=event_at, provider_name=provider_name,
    )


def enqueue_order_paid_email(
    db: Session, *, order: Order, provider_name: str | None = None,
) -> PendingEmailJob | None:
    return _enqueue_order(db, order, "order_paid", provider_name, event_at=order.paid_at)


def enqueue_order_shipped_email(
    db: Session, *, order: Order, tracking_code: str,
    tracking_carrier: str | None = None, provider_name: str | None = None,
) -> PendingEmailJob | None:
    return _enqueue_order(
        db, order, "order_shipped", provider_name,
        tracking_code=tracking_code, tracking_carrier=tracking_carrier,
    )


def enqueue_order_refunded_email(
    db: Session, *, order: Order, provider_name: str | None = None,
    refunded_at: datetime | None = None,
) -> PendingEmailJob | None:
    return _enqueue_order(db, order, "order_refunded", provider_name, event_at=refunded_at)


def _render(job: PendingEmailJob) -> EmailMessage:
    payload = job.payload
    if "message" in payload:
        return EmailMessage(**payload["message"], idempotency_key=job.key)
    if job.template == "account_verification":
        if not job.verification_url:
            raise ValueError("Missing verification URL")
        rendered = render_account_verification_email(
            user_name=payload["user_name"], verification_url=job.verification_url,
            expire_hours=payload["expire_hours"],
        )
    elif job.template == "password_reset":
        if not job.reset_url:
            raise ValueError("Missing password reset URL")
        rendered = render_password_reset_email(
            user_name=payload["user_name"],
            reset_url=job.reset_url,
            expire_minutes=payload["expire_minutes"],
        )
    else:
        data = payload["order"].copy()
        data["items"] = tuple(OrderItemEmailSnapshot(**item) for item in data["items"])
        for field in ("created_at", "paid_at"):
            if data[field]:
                data[field] = datetime.fromisoformat(data[field])
        order = OrderEmailSnapshot(**data)
        url = payload["order_url"]
        if job.template == "order_paid":
            rendered = render_order_paid_email(order=order, order_url=url)
        elif job.template == "order_shipped":
            rendered = render_order_shipped_email(
                order=order, order_url=url, tracking_code=payload["tracking_code"],
                tracking_carrier=payload["tracking_carrier"],
            )
        elif job.template == "order_refunded":
            rendered = render_order_refunded_email(order=order, order_url=url, refunded_at=job.event_at)
        else:
            raise ValueError("Unsupported template")
    return EmailMessage(
        to=job.recipient, idempotency_key=job.key, sender=settings.email_from, **asdict(rendered)
    )


def _current_attempt(job: PendingEmailJob):
    # Uma resposta atrasada não pode sobrescrever o resultado de outro claim.
    return update(EmailDelivery).where(
        EmailDelivery.id == job.delivery_id,
        EmailDelivery.attempts == job.attempt,
        EmailDelivery.status == EmailDeliveryStatus.PENDING,
    )


def _activate_token(db: Session, token_id: uuid.UUID) -> None:
    token_type = EmailVerificationToken
    user = db.scalar(
        select(User).join(token_type, token_type.user_id == User.id)
        .where(token_type.id == token_id).with_for_update(of=User)
    )
    if not user or not user.is_active or user.email_verified_at:
        return
    token = db.get(token_type, token_id, with_for_update=True)
    if not token or token.used_at is not None:
        return
    db.execute(
        update(token_type)
        # Inclui envios anteriores ainda em trânsito. Uma resposta atrasada
        # não deve invalidar o link mais recente já aceito pelo provedor.
        .where(
            token_type.user_id == user.id,
            token_type.id != token.id,
            token_type.used_at.is_(None),
            token_type.created_at <= token.created_at,
        )
        .values(active=False, used_at=datetime.now(UTC))
    )
    token.active = True


def dispatch_email_job(
    job: PendingEmailJob | None, *, provider: EmailProvider | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> EmailDeliveryStatus | None:
    if job is None:
        return None
    make_session = session_factory or SessionLocal
    # Só uma rejeição definitiva do provedor autoriza trocar a chave.
    uncertain = True
    try:
        provider = provider or get_email_provider()
        message = _render(job)
        if "message" not in job.payload:
            values: dict[str, object] = {"subject": message.subject[:255]}
            if job.template not in {"account_verification", "password_reset"}:
                # Congela o conteúdo antes do primeiro HTTP, inclusive se o processo cair.
                frozen = asdict(message)
                del frozen["idempotency_key"]
                values["payload"] = {"message": frozen}
            with make_session() as db, db.begin():
                if not db.scalar(_current_attempt(job).values(**values).returning(EmailDelivery.id)):
                    return None

        result = provider.send(message)
        with make_session() as db, db.begin():
            saved = db.scalar(
                _current_attempt(job).values(
                    status=EmailDeliveryStatus.SENT, sent_at=datetime.now(UTC),
                    provider=provider.provider_name, provider_message_id=result.provider_message_id,
                    error_message=None, last_error_uncertain=False,
                ).returning(EmailDelivery.id)
            )
            if saved and job.template == "account_verification":
                _activate_token(db, uuid.UUID(job.payload["token_id"]))
        return EmailDeliveryStatus.SENT if saved else None
    except EmailProviderError as exc:
        uncertain = exc.uncertain
        error = sanitize_error_message(str(exc))
    except Exception as exc:
        error = f"Email delivery error: {type(exc).__name__}"

    logger.warning("Email delivery failed delivery_id=%s", job.delivery_id)
    try:
        with make_session() as db, db.begin():
            db.execute(_current_attempt(job).values(
                status=EmailDeliveryStatus.FAILED, error_message=error,
                last_error_uncertain=uncertain,
            ))
    except Exception:
        logger.error("Failed to persist email delivery status delivery_id=%s", job.delivery_id)
    return EmailDeliveryStatus.FAILED
