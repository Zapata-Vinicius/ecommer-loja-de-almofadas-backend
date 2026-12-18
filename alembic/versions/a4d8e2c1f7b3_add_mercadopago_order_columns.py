"""add mercadopago preference and payment id columns to orders

Revision ID: a4d8e2c1f7b3
Revises: 9c4e7f1a2b80
Create Date: 2026-12-17 22:00:00.000000

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "a4d8e2c1f7b3"
down_revision: str | Sequence[str] | None = "9c4e7f1a2b80"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("mp_preference_id", sa.String(length=255), nullable=True))
    op.add_column("orders", sa.Column("mp_payment_id", sa.String(length=255), nullable=True))
    op.create_index(
        op.f("ix_orders_mp_preference_id"),
        "orders",
        ["mp_preference_id"],
        unique=False,
    )
    op.create_unique_constraint(
        op.f("uq_orders_mp_payment_id"),
        "orders",
        ["mp_payment_id"],
    )


def downgrade() -> None:
    op.drop_constraint(op.f("uq_orders_mp_payment_id"), "orders", type_="unique")
    op.drop_index(op.f("ix_orders_mp_preference_id"), table_name="orders")
    op.drop_column("orders", "mp_payment_id")
    op.drop_column("orders", "mp_preference_id")
