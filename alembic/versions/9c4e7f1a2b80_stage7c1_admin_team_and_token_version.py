"""stage 7c-1 admin team primary admin and token version

Revision ID: 9c4e7f1a2b80
Revises: f3a8b6c1d490
Create Date: 2026-12-16 21:15:00.000000

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "9c4e7f1a2b80"
down_revision: str | Sequence[str] | None = "f3a8b6c1d490"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "is_primary_admin",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "token_version",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.alter_column(
        "users",
        "cpf_cnpj",
        existing_type=sa.String(length=18),
        nullable=True,
    )
    op.alter_column(
        "users",
        "phone",
        existing_type=sa.String(length=32),
        nullable=True,
    )
    op.create_check_constraint(
        op.f("ck_users_primary_admin_must_be_admin"),
        "users",
        "NOT is_primary_admin OR role = 'admin'",
    )
    op.create_check_constraint(
        op.f("ck_users_token_version_positive"),
        "users",
        "token_version >= 1",
    )

    # Backfill seguro: se houver admins ativos e nenhum marcado como admin principal,
    # promove automaticamente o admin ativo mais antigo (created_at ASC, id ASC).
    op.execute(
        sa.text(
            """
            UPDATE users
            SET is_primary_admin = TRUE
            WHERE id = (
                SELECT id
                FROM users
                WHERE role = 'admin' AND is_active = TRUE
                ORDER BY created_at ASC, id ASC
                LIMIT 1
            )
            AND NOT EXISTS (
                SELECT 1
                FROM users
                WHERE is_primary_admin = TRUE
            )
            """
        )
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_users_token_version_positive"),
        "users",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_users_primary_admin_must_be_admin"),
        "users",
        type_="check",
    )

    # Preenche linhas com cpf_cnpj/phone NULL em SQL puro (compatível com --sql offline).
    # cpf_cnpj possui índice único sobre dígitos (uq_users_normalized_document) e
    # VARCHAR(18): gera sequência de 14 dígitos (90000000000001+) excluindo qualquer
    # documento normalizado já existente na tabela.
    op.execute(
        sa.text(
            """
            WITH missing AS (
                SELECT id, ROW_NUMBER() OVER (ORDER BY id) AS rn
                FROM users
                WHERE cpf_cnpj IS NULL
            ),
            existing_docs AS (
                SELECT regexp_replace(cpf_cnpj, '[^0-9]', '', 'g') AS doc
                FROM users
                WHERE cpf_cnpj IS NOT NULL
            ),
            candidates AS (
                SELECT
                    cand,
                    ROW_NUMBER() OVER (ORDER BY cand) AS rn
                FROM (
                    SELECT (90000000000000::bigint + g)::text AS cand
                    FROM generate_series(1, (SELECT COUNT(*) FROM users)) AS g
                ) AS seq
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM existing_docs AS e
                    WHERE e.doc = seq.cand
                )
            )
            UPDATE users AS u
            SET cpf_cnpj = c.cand
            FROM missing AS m
            JOIN candidates AS c ON c.rn = m.rn
            WHERE u.id = m.id
            """
        )
    )

    op.execute(
        sa.text(
            """
            UPDATE users
            SET phone = '0000000000'
            WHERE phone IS NULL
            """
        )
    )

    op.alter_column(
        "users",
        "phone",
        existing_type=sa.String(length=32),
        nullable=False,
    )
    op.alter_column(
        "users",
        "cpf_cnpj",
        existing_type=sa.String(length=18),
        nullable=False,
    )
    op.drop_column("users", "updated_at")
    op.drop_column("users", "token_version")
    op.drop_column("users", "is_primary_admin")
    op.drop_column("users", "is_active")
