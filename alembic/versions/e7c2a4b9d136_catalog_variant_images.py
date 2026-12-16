"""Associate catalog images with optional product variants."""

from alembic import op
import sqlalchemy as sa

revision = "e7c2a4b9d136"
down_revision = "d9e5f3a7b2c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_product_variants_id_product_id",
        "product_variants",
        ["id", "product_id"],
    )
    op.add_column("product_images", sa.Column("variant_id", sa.UUID(), nullable=True))
    op.create_index("ix_product_images_variant_id", "product_images", ["variant_id"])
    op.create_foreign_key(
        "fk_product_images_variant_id_product_id",
        "product_images",
        "product_variants",
        ["variant_id", "product_id"],
        ["id", "product_id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_product_images_variant_id_product_id",
        "product_images",
        type_="foreignkey",
    )
    op.drop_index("ix_product_images_variant_id", table_name="product_images")
    op.drop_column("product_images", "variant_id")
    op.drop_constraint(
        "uq_product_variants_id_product_id",
        "product_variants",
        type_="unique",
    )
