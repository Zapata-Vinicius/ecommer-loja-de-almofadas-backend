"""Persist Mercado Pago checkout URLs and actual stock reservations."""

from alembic import op
import sqlalchemy as sa

revision = "b5f9a3d2e014"
down_revision = "a4d8e2c1f7b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("mp_checkout_url", sa.String(2048), nullable=True))
    # Existing orders do not record whether a variant was made to order at purchase.
    op.add_column("order_items", sa.Column("reserved_stock_qty", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_order_items_reserved_stock_qty_range"),
        "order_items",
        "reserved_stock_qty >= 0 AND reserved_stock_qty <= quantity",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_order_items_reserved_stock_qty_range"), "order_items", type_="check"
    )
    op.drop_column("order_items", "reserved_stock_qty")
    op.drop_column("orders", "mp_checkout_url")
