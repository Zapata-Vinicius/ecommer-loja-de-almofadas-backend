import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Enum as SAEnum, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.order import Order


class NfeStatus(str, enum.Enum):
    PENDING = "PENDING"
    AUTHORIZED = "AUTHORIZED"
    REJECTED = "REJECTED"


class LabelStatus(str, enum.Enum):
    PENDING = "PENDING"
    CREATED = "CREATED"
    FAILED = "FAILED"


class ShipmentAndInvoice(Base):
    __tablename__ = "shipments_and_invoices"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    bling_order_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    nfe_status: Mapped[NfeStatus] = mapped_column(
        SAEnum(
            NfeStatus,
            name="nfe_status",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=NfeStatus.PENDING,
        server_default=NfeStatus.PENDING.value,
    )
    nfe_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    nfe_pdf_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    shipping_provider: Mapped[str | None] = mapped_column(String(120), nullable=True)
    label_status: Mapped[LabelStatus] = mapped_column(
        SAEnum(
            LabelStatus,
            name="label_status",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=LabelStatus.PENDING,
        server_default=LabelStatus.PENDING.value,
    )
    label_pdf_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    tracking_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    tracking_carrier: Mapped[str | None] = mapped_column(String(120))
    # Snapshot do operador preservado mesmo se a conta administrativa for removida.
    manual_tracking_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    manual_tracking_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    order: Mapped["Order"] = relationship(back_populates="shipment_and_invoice")
