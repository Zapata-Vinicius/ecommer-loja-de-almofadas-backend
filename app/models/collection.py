from datetime import datetime
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.product import Product


class Collection(Base):
    __tablename__ = "collections"
    __table_args__ = (
        CheckConstraint("home_position >= 0", name="home_position_non_negative"),
        CheckConstraint(
            "home_layout IN ('full_bleed', 'diptych')",
            name="home_layout_valid",
        ),
        CheckConstraint(
            "home_motion IN ('none', 'ken_burns', 'lookbook_fade')",
            name="home_motion_valid",
        ),
        CheckConstraint(
            "home_text_tone IN ('light', 'dark')",
            name="home_text_tone_valid",
        ),
        CheckConstraint(
            "ends_at IS NULL OR starts_at IS NULL OR ends_at > starts_at",
            name="ends_after_starts",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    slug: Mapped[str] = mapped_column(
        String(150), unique=True, index=True, nullable=False
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    featured_on_home: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    home_position: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    home_headline: Mapped[str | None] = mapped_column(String(150), nullable=True)
    home_cta_label: Mapped[str] = mapped_column(
        String(60),
        nullable=False,
        default="Ver coleção",
        server_default=text("'Ver coleção'"),
    )
    home_layout: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="full_bleed",
        server_default=text("'full_bleed'"),
    )
    home_motion: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="none",
        server_default=text("'none'"),
    )
    home_text_tone: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
        default="light",
        server_default=text("'light'"),
    )
    starts_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    product_links: Mapped[list["CollectionProduct"]] = relationship(
        back_populates="collection",
        cascade="all, delete-orphan",
        order_by="CollectionProduct.position.asc()",
    )
    media: Mapped[list["CollectionMedia"]] = relationship(
        back_populates="collection",
        cascade="all, delete-orphan",
        order_by="CollectionMedia.position.asc(), CollectionMedia.created_at.asc()",
    )


class CollectionProduct(Base):
    __tablename__ = "collection_products"
    __table_args__ = (
        CheckConstraint("position >= 0", name="position_non_negative"),
        Index(
            "ix_collection_products_collection_id_position",
            "collection_id",
            "position",
        ),
    )

    collection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("collections.id", ondelete="CASCADE"),
        primary_key=True,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="CASCADE"),
        primary_key=True,
    )
    position: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    collection: Mapped["Collection"] = relationship(back_populates="product_links")
    product: Mapped["Product"] = relationship()


class CollectionMedia(Base):
    __tablename__ = "collection_media"
    __table_args__ = (
        CheckConstraint("position >= 0", name="position_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    collection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("collections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    file_key: Mapped[str] = mapped_column(String(500), unique=True, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    alt_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    position: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    collection: Mapped["Collection"] = relationship(back_populates="media")
