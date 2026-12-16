"""stage 7a editorial collections and home showcase tables

Revision ID: f3a8b6c1d490
Revises: e7c2a4b9d136
Create Date: 2026-12-15 23:20:00.000000

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "f3a8b6c1d490"
down_revision: str | Sequence[str] | None = "e7c2a4b9d136"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "collections",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("slug", sa.String(length=150), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "featured_on_home",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "home_position",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("home_headline", sa.String(length=150), nullable=True),
        sa.Column(
            "home_cta_label",
            sa.String(length=60),
            nullable=False,
            server_default=sa.text("'Ver coleção'"),
        ),
        sa.Column(
            "home_layout",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'full_bleed'"),
        ),
        sa.Column(
            "home_motion",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'none'"),
        ),
        sa.Column(
            "home_text_tone",
            sa.String(length=10),
            nullable=False,
            server_default=sa.text("'light'"),
        ),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "home_position >= 0",
            name=op.f("ck_collections_home_position_non_negative"),
        ),
        sa.CheckConstraint(
            "home_layout IN ('full_bleed', 'diptych')",
            name=op.f("ck_collections_home_layout_valid"),
        ),
        sa.CheckConstraint(
            "home_motion IN ('none', 'ken_burns', 'lookbook_fade')",
            name=op.f("ck_collections_home_motion_valid"),
        ),
        sa.CheckConstraint(
            "home_text_tone IN ('light', 'dark')",
            name=op.f("ck_collections_home_text_tone_valid"),
        ),
        sa.CheckConstraint(
            "ends_at IS NULL OR starts_at IS NULL OR ends_at > starts_at",
            name=op.f("ck_collections_ends_after_starts"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_collections")),
    )
    op.create_index(
        op.f("ix_collections_slug"),
        "collections",
        ["slug"],
        unique=True,
    )

    op.create_table(
        "collection_products",
        sa.Column("collection_id", sa.UUID(), nullable=False),
        sa.Column("product_id", sa.UUID(), nullable=False),
        sa.Column(
            "position",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.CheckConstraint(
            "position >= 0",
            name=op.f("ck_collection_products_position_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["collection_id"],
            ["collections.id"],
            name=op.f("fk_collection_products_collection_id_collections"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name=op.f("fk_collection_products_product_id_products"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "collection_id",
            "product_id",
            name=op.f("pk_collection_products"),
        ),
    )
    op.create_index(
        "ix_collection_products_collection_id_position",
        "collection_products",
        ["collection_id", "position"],
        unique=False,
    )

    op.create_table(
        "collection_media",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("collection_id", sa.UUID(), nullable=False),
        sa.Column("file_key", sa.String(length=500), nullable=False),
        sa.Column("mime_type", sa.String(length=100), nullable=False),
        sa.Column("alt_text", sa.String(length=200), nullable=True),
        sa.Column(
            "position",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "position >= 0",
            name=op.f("ck_collection_media_position_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["collection_id"],
            ["collections.id"],
            name=op.f("fk_collection_media_collection_id_collections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_collection_media")),
        sa.UniqueConstraint("file_key", name=op.f("uq_collection_media_file_key")),
    )
    op.create_index(
        op.f("ix_collection_media_collection_id"),
        "collection_media",
        ["collection_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_collection_media_collection_id"),
        table_name="collection_media",
    )
    op.drop_table("collection_media")

    op.drop_index(
        "ix_collection_products_collection_id_position",
        table_name="collection_products",
    )
    op.drop_table("collection_products")

    op.drop_index(
        op.f("ix_collections_slug"),
        table_name="collections",
    )
    op.drop_table("collections")
