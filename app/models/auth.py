from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID as UUIDType
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import UUIDPrimaryKeyMixin


class AuthAttempt(Base):
    __tablename__ = "auth_attempts"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[int] = mapped_column(BigInteger, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (Index("ix_auth_attempts_window_start", "window_start"),)


class MfaRecoveryEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "mfa_recovery_events"

    # Retain the audit identifier even if the account is later removed.
    usuario_id: Mapped[UUID] = mapped_column(UUIDType(as_uuid=True), nullable=False)
    event: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_mfa_recovery_events_usuario_id", "usuario_id"),)
