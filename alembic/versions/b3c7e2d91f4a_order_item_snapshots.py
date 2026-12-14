"""order item snapshots, custom_file_key and money/stock check constraints

Revision ID: b3c7e2d91f4a
Revises: a91e24b65f03
Create Date: 2026-12-14 14:20:00.000000

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "b3c7e2d91f4a"
down_revision: str | Sequence[str] | None = "a91e24b65f03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PRINT_MODE = postgresql.ENUM(
    "ready_made", "custom", "both", name="print_mode", create_type=False
)


def upgrade() -> None:
    # 1) Novas colunas como NULL para permitir backfill de linhas existentes.
    op.add_column("order_items", sa.Column("product_id", sa.UUID(), nullable=True))
    op.add_column(
        "order_items",
        sa.Column("position", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "order_items", sa.Column("product_name_snapshot", sa.String(255), nullable=True)
    )
    op.add_column("order_items", sa.Column("sku_snapshot", sa.String(100), nullable=True))
    op.add_column(
        "order_items",
        sa.Column(
            "variant_attributes_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.add_column("order_items", sa.Column("print_mode_snapshot", PRINT_MODE, nullable=True))

    # 2) Backfill via JOIN com o catálogo atual.
    op.execute(
        """
        UPDATE order_items AS oi
           SET product_id = p.id,
               product_name_snapshot = p.name,
               sku_snapshot = pv.sku,
               variant_attributes_snapshot = pv.attributes,
               print_mode_snapshot = p.print_mode
          FROM product_variants AS pv
          JOIN products AS p ON p.id = pv.product_id
         WHERE pv.id = oi.variant_id
        """
    )

    # 3) NOT NULL após backfill.
    for column in (
        "product_id",
        "product_name_snapshot",
        "sku_snapshot",
        "variant_attributes_snapshot",
        "print_mode_snapshot",
    ):
        op.alter_column("order_items", column, nullable=False)

    op.create_foreign_key(
        op.f("fk_order_items_product_id_products"),
        "order_items",
        "products",
        ["product_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        op.f("ix_order_items_product_id"), "order_items", ["product_id"], unique=False
    )

    # 4) custom_file_url -> custom_file_key (guardamos a chave do storage, não URL).
    op.alter_column("order_items", "custom_file_url", new_column_name="custom_file_key")

    # 5) Check constraints.
    op.create_check_constraint(
        op.f("ck_order_items_quantity_positive"), "order_items", "quantity > 0"
    )
    op.create_check_constraint(
        op.f("ck_order_items_unit_price_cents_non_negative"),
        "order_items",
        "unit_price_cents >= 0",
    )
    op.create_check_constraint(
        op.f("ck_orders_subtotal_cents_non_negative"), "orders", "subtotal_cents >= 0"
    )
    op.create_check_constraint(
        op.f("ck_orders_shipping_cents_non_negative"), "orders", "shipping_cents >= 0"
    )
    op.create_check_constraint(
        op.f("ck_orders_total_cents_non_negative"), "orders", "total_cents >= 0"
    )
    op.create_check_constraint(
        op.f("ck_product_variants_stock_qty_non_negative"),
        "product_variants",
        "stock_qty IS NULL OR stock_qty >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_product_variants_stock_qty_non_negative"), "product_variants", type_="check"
    )
    op.drop_constraint(op.f("ck_orders_total_cents_non_negative"), "orders", type_="check")
    op.drop_constraint(op.f("ck_orders_shipping_cents_non_negative"), "orders", type_="check")
    op.drop_constraint(op.f("ck_orders_subtotal_cents_non_negative"), "orders", type_="check")
    op.drop_constraint(
        op.f("ck_order_items_unit_price_cents_non_negative"), "order_items", type_="check"
    )
    op.drop_constraint(op.f("ck_order_items_quantity_positive"), "order_items", type_="check")

    op.alter_column("order_items", "custom_file_key", new_column_name="custom_file_url")

    op.drop_index(op.f("ix_order_items_product_id"), table_name="order_items")
    op.drop_constraint(
        op.f("fk_order_items_product_id_products"), "order_items", type_="foreignkey"
    )
    op.drop_column("order_items", "print_mode_snapshot")
    op.drop_column("order_items", "variant_attributes_snapshot")
    op.drop_column("order_items", "sku_snapshot")
    op.drop_column("order_items", "product_name_snapshot")
    op.drop_column("order_items", "position")
    op.drop_column("order_items", "product_id")
