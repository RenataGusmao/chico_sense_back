"""adicionar campos mfa em usuarios

Revision ID: 54205b922c9d
Revises: 20261124_0011_parceiros
Create Date: 2026-12-03 19:40:00.385185
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '54205b922c9d'
down_revision: Union[str, None] = '20261124_0011_parceiros'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "usuarios",
        sa.Column(
            "mfa_enabled",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.add_column(
        "usuarios",
        sa.Column("mfa_secret", sa.Text(), nullable=True),
    )
    op.add_column("usuarios", sa.Column("mfa_last_counter", sa.BigInteger()))
    op.add_column(
        "usuarios",
        sa.Column("mfa_failed_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("usuarios", sa.Column("mfa_attempts_reset_at", sa.BigInteger()))


def downgrade() -> None:
    op.drop_column("usuarios", "mfa_attempts_reset_at")
    op.drop_column("usuarios", "mfa_failed_attempts")
    op.drop_column("usuarios", "mfa_last_counter")
    op.drop_column("usuarios", "mfa_secret")
    op.drop_column("usuarios", "mfa_enabled")

