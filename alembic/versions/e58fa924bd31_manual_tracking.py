"""Record manual tracking and its administrator."""

from alembic import op
import sqlalchemy as sa

revision = "e58fa924bd31"
down_revision = "d4e7f2a8b1c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("shipments_and_invoices", sa.Column("tracking_carrier", sa.String(120)))
    op.add_column("shipments_and_invoices", sa.Column("manual_tracking_by", sa.Uuid()))
    op.add_column("shipments_and_invoices", sa.Column("manual_tracking_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    for column in ("manual_tracking_at", "manual_tracking_by", "tracking_carrier"):
        op.drop_column("shipments_and_invoices", column)
