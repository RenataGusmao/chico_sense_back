from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, Boolean, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, Index, false, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import ModelBase

if TYPE_CHECKING:
    from app.models.empresa import Empresa


class Perfil(ModelBase, Base):
    __tablename__ = "perfis"

    nome: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    descricao: Mapped[str | None] = mapped_column(Text)

    usuarios: Mapped[list[Usuario]] = relationship(back_populates="perfil")


class Usuario(ModelBase, Base):
    __tablename__ = "usuarios"

    nome: Mapped[str] = mapped_column(String(150), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    senha_hash: Mapped[str | None] = mapped_column(String(255))
    ativo: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Autenticacao multifator (MFA)
    mfa_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )

    mfa_secret: Mapped[str | None] = mapped_column(Text)
    mfa_last_counter: Mapped[int | None] = mapped_column(BigInteger)
    mfa_failed_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"), nullable=False)
    mfa_attempts_reset_at: Mapped[int | None] = mapped_column(BigInteger)
    auth_version: Mapped[int] = mapped_column(Integer, server_default=text("0"), nullable=False)
    mfa_recovery_pending: Mapped[bool] = mapped_column(Boolean, server_default=false(), nullable=False)
    mfa_recovery_hashes: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    mfa_recovery_batch: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    mfa_recovery_acknowledged: Mapped[bool] = mapped_column(Boolean, server_default=false(), nullable=False)

    perfil_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("perfis.id"),
    )

    perfil: Mapped[Perfil | None] = relationship(back_populates="usuarios")
    empresas: Mapped[list[EmpresaUsuario]] = relationship(back_populates="usuario")

    __table_args__ = (
        Index("ix_usuarios_email", email, unique=False),
        Index("uq_usuarios_email_normalizado", func.lower(func.trim(email)), unique=True),
    )


class EmpresaUsuario(ModelBase, Base):
    __tablename__ = "empresas_usuarios"
    __table_args__ = (
        UniqueConstraint("empresa_id", "usuario_id", name="uq_empresa_usuario"),
    )

    empresa_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("empresas.id"),
        nullable=False,
    )
    usuario_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("usuarios.id"),
        nullable=False,
    )
    cargo: Mapped[str | None] = mapped_column(String(120))
    ativo: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    empresa: Mapped[Empresa] = relationship(back_populates="usuarios")
    usuario: Mapped[Usuario] = relationship(back_populates="empresas")
