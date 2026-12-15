"""stage 4a shipping, payment provider metadata and idempotency keys

Revision ID: c8f4a1d2e5b9
Revises: b3c7e2d91f4a
Create Date: 2026-12-14 22:15:00.000000

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "c8f4a1d2e5b9"
down_revision: str | Sequence[str] | None = "b3c7e2d91f4a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("shipping_service_code", sa.String(64), nullable=True))
    op.add_column("orders", sa.Column("shipping_service_name", sa.String(120), nullable=True))
    op.add_column("orders", sa.Column("shipping_estimated_days", sa.Integer(), nullable=True))
    op.add_column("orders", sa.Column("payment_provider", sa.String(64), nullable=True))

    op.create_check_constraint(
        op.f("ck_orders_shipping_estimated_days_non_negative"),
        "orders",
        "shipping_estimated_days IS NULL OR shipping_estimated_days >= 0",
    )
    op.create_index(
        "uq_orders_payment_provider_external_payment_id",
        "orders",
        ["payment_provider", "external_payment_id"],
        unique=True,
        postgresql_where=sa.text("external_payment_id IS NOT NULL"),
    )

    op.create_table(
        "idempotency_keys",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_idempotency_keys_order_id_orders"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_idempotency_keys_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_idempotency_keys")),
        sa.UniqueConstraint("user_id", "key", name="uq_idempotency_keys_user_key"),
    )
    op.create_index(
        op.f("ix_idempotency_keys_user_id"), "idempotency_keys", ["user_id"], unique=False
    )
    op.create_index(
        op.f("ix_idempotency_keys_order_id"), "idempotency_keys", ["order_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_idempotency_keys_order_id"), table_name="idempotency_keys")
    op.drop_index(op.f("ix_idempotency_keys_user_id"), table_name="idempotency_keys")
    op.drop_table("idempotency_keys")

    op.drop_index("uq_orders_payment_provider_external_payment_id", table_name="orders")
    op.drop_constraint(
        op.f("ck_orders_shipping_estimated_days_non_negative"), "orders", type_="check"
    )
    op.drop_column("orders", "payment_provider")
    op.drop_column("orders", "shipping_estimated_days")
    op.drop_column("orders", "shipping_service_name")
    op.drop_column("orders", "shipping_service_code")
