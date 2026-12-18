"""Record when an order has completed stock reservation."""

from alembic import op
import sqlalchemy as sa

revision = "c6e8b1f4a902"
down_revision = "b5f9a3d2e014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column("stock_reserved", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("orders", "stock_reserved")
