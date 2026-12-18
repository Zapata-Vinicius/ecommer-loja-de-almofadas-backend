import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

from app.models.product import PrintMode

if TYPE_CHECKING:
    from app.models.email import EmailDelivery
    from app.models.product import Product, ProductVariant
    from app.models.shipment_invoice import ShipmentAndInvoice
    from app.models.user import User


class PaymentStatus(str, enum.Enum):
    PENDING = "PENDING"
    PAID = "PAID"
    FAILED = "FAILED"
    REFUNDED = "REFUNDED"


class FulfillmentStatus(str, enum.Enum):
    PENDING_PAYMENT = "PENDING_PAYMENT"
    PAID_IN_PRODUCTION = "PAID_IN_PRODUCTION"
    READY_TO_SHIP = "READY_TO_SHIP"
    INVOICED = "INVOICED"
    LABEL_CREATED = "LABEL_CREATED"
    SHIPPED = "SHIPPED"
    DELIVERED = "DELIVERED"
    ERROR = "ERROR"


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("subtotal_cents >= 0", name="subtotal_cents_non_negative"),
        CheckConstraint("shipping_cents >= 0", name="shipping_cents_non_negative"),
        CheckConstraint("total_cents >= 0", name="total_cents_non_negative"),
        CheckConstraint(
            "shipping_estimated_days IS NULL OR shipping_estimated_days >= 0",
            name="shipping_estimated_days_non_negative",
        ),
        Index(
            "uq_orders_payment_provider_external_payment_id",
            "payment_provider",
            "external_payment_id",
            unique=True,
            postgresql_where=text("external_payment_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    shipping_address_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False
    )
    subtotal_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    shipping_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    total_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    shipping_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    shipping_service_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    shipping_service_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    shipping_service_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    shipping_carrier: Mapped[str | None] = mapped_column(String(120), nullable=True)
    shipping_estimated_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payment_status: Mapped[PaymentStatus] = mapped_column(
        SAEnum(
            PaymentStatus,
            name="payment_status",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=PaymentStatus.PENDING,
        server_default=PaymentStatus.PENDING.value,
    )
    fulfillment_status: Mapped[FulfillmentStatus] = mapped_column(
        SAEnum(
            FulfillmentStatus,
            name="fulfillment_status",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=FulfillmentStatus.PENDING_PAYMENT,
        server_default=FulfillmentStatus.PENDING_PAYMENT.value,
    )
    stock_reserved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    payment_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    external_payment_id: Mapped[str | None] = mapped_column(
        String(255), unique=True, nullable=True
    )
    mp_preference_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True
    )
    mp_checkout_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    mp_payment_id: Mapped[str | None] = mapped_column(
        String(255), unique=True, nullable=True
    )
    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user: Mapped["User"] = relationship(back_populates="orders")
    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="OrderItem.position",
    )
    shipment_and_invoice: Mapped["ShipmentAndInvoice | None"] = relationship(
        back_populates="order", uselist=False, cascade="all, delete-orphan"
    )
    email_deliveries: Mapped[list["EmailDelivery"]] = relationship(
        back_populates="order",
        order_by="(EmailDelivery.created_at.desc(), EmailDelivery.id.desc())",
    )


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("unit_price_cents >= 0", name="unit_price_cents_non_negative"),
        CheckConstraint(
            "reserved_stock_qty >= 0 AND reserved_stock_qty <= quantity",
            name="reserved_stock_qty_range",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    variant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("product_variants.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    # Ordem das linhas como enviadas pelo cliente (estável no detalhe do pedido).
    position: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    # NULL identifies older items whose original reservation was not recorded.
    reserved_stock_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unit_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)

    # Snapshots: mudanças futuras no catálogo não alteram pedidos antigos.
    product_name_snapshot: Mapped[str] = mapped_column(String(255), nullable=False)
    sku_snapshot: Mapped[str] = mapped_column(String(100), nullable=False)
    variant_attributes_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False
    )
    print_mode_snapshot: Mapped[PrintMode] = mapped_column(
        SAEnum(
            PrintMode,
            name="print_mode",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
            create_type=False,
        ),
        nullable=False,
    )

    customization_data: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True
    )
    # Chave no Object Storage (nunca URL pública nem BLOB).
    custom_file_key: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    order: Mapped["Order"] = relationship(back_populates="items")
    variant: Mapped["ProductVariant"] = relationship(back_populates="order_items")
    product: Mapped["Product"] = relationship()
