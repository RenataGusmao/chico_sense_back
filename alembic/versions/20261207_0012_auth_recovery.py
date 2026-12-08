"""Add MFA recovery and authentication attempt tracking."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "20261207_0012_auth_recovery"
down_revision = "54205b922c9d"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("usuarios", sa.Column("auth_version", sa.Integer(), server_default=sa.text("0"), nullable=False))
    op.add_column("usuarios", sa.Column("mfa_recovery_pending", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("usuarios", sa.Column("mfa_recovery_hashes", sa.JSON(none_as_null=True)))
    op.add_column("usuarios", sa.Column("mfa_recovery_batch", UUID(as_uuid=True)))
    op.add_column("usuarios", sa.Column("mfa_recovery_acknowledged", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.create_table(
        "auth_attempts",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("window_start", sa.BigInteger(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
    )
    op.create_index("ix_auth_attempts_window_start", "auth_attempts", ["window_start"])
    op.create_table(
        "mfa_recovery_events",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("usuario_id", UUID(as_uuid=True), nullable=False),
        sa.Column("event", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_mfa_recovery_events_usuario_id", "mfa_recovery_events", ["usuario_id"])


def downgrade():
    op.drop_index("ix_mfa_recovery_events_usuario_id", table_name="mfa_recovery_events")
    op.drop_table("mfa_recovery_events")
    op.drop_index("ix_auth_attempts_window_start", table_name="auth_attempts")
    op.drop_table("auth_attempts")
    op.drop_column("usuarios", "mfa_recovery_acknowledged")
    op.drop_column("usuarios", "mfa_recovery_batch")
    op.drop_column("usuarios", "mfa_recovery_hashes")
    op.drop_column("usuarios", "mfa_recovery_pending")
    op.drop_column("usuarios", "auth_version")
