"""stage 10 melhorenvio shipping metadata and product variant dimension bounds

Revision ID: d4e7f2a8b1c3
Revises: c6e8b1f4a902
Create Date: 2026-12-18 15:05:00.000000

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "d4e7f2a8b1c3"
down_revision: str | Sequence[str] | None = "c6e8b1f4a902"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Novas gravações são verificadas imediatamente. Validar o legado após saneamento.
    op.create_check_constraint(
        op.f("ck_product_variants_weight_grams_range"),
        "product_variants",
        "weight_grams > 0 AND weight_grams <= 100000",
        postgresql_not_valid=True,
    )
    op.create_check_constraint(
        op.f("ck_product_variants_height_cm_range"),
        "product_variants",
        "height_cm > 0 AND height_cm <= 300",
        postgresql_not_valid=True,
    )
    op.create_check_constraint(
        op.f("ck_product_variants_width_cm_range"),
        "product_variants",
        "width_cm > 0 AND width_cm <= 300",
        postgresql_not_valid=True,
    )
    op.create_check_constraint(
        op.f("ck_product_variants_length_cm_range"),
        "product_variants",
        "length_cm > 0 AND length_cm <= 300",
        postgresql_not_valid=True,
    )

    # shipping_service_name e shipping_estimated_days já foram criadas na Etapa 4A.
    op.add_column("orders", sa.Column("shipping_provider", sa.String(64), nullable=True))
    op.add_column("orders", sa.Column("shipping_service_id", sa.String(64), nullable=True))
    op.add_column("orders", sa.Column("shipping_carrier", sa.String(120), nullable=True))


def downgrade() -> None:
    op.drop_column("orders", "shipping_carrier")
    op.drop_column("orders", "shipping_service_id")
    op.drop_column("orders", "shipping_provider")

    op.drop_constraint(
        op.f("ck_product_variants_length_cm_range"), "product_variants", type_="check"
    )
    op.drop_constraint(
        op.f("ck_product_variants_width_cm_range"), "product_variants", type_="check"
    )
    op.drop_constraint(
        op.f("ck_product_variants_height_cm_range"), "product_variants", type_="check"
    )
    op.drop_constraint(
        op.f("ck_product_variants_weight_grams_range"), "product_variants", type_="check"
    )
