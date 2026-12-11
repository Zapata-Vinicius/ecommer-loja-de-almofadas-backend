"""Ensure email and document are unique, including different formatting."""
from alembic import op
import sqlalchemy as sa

revision = "a91e24b65f03"
down_revision = "48dbdd0afeaa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    duplicates = connection.execute(sa.text("""
        SELECT 1 FROM users GROUP BY regexp_replace(cpf_cnpj, '[^0-9]', '', 'g') HAVING count(*) > 1
        UNION ALL
        SELECT 1 FROM users GROUP BY lower(btrim(email)) HAVING count(*) > 1
        LIMIT 1
    """)).first()
    if duplicates:
        raise RuntimeError("Existem CPFs/CNPJs ou e-mails duplicados. Resolva as contas duplicadas antes de aplicar esta migração.")
    op.execute("CREATE UNIQUE INDEX uq_users_normalized_document ON users (regexp_replace(cpf_cnpj, '[^0-9]', '', 'g'))")
    op.execute("CREATE UNIQUE INDEX uq_users_normalized_email ON users (lower(btrim(email)))")


def downgrade() -> None:
    op.execute("DROP INDEX uq_users_normalized_email")
    op.execute("DROP INDEX uq_users_normalized_document")
