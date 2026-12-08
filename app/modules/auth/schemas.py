from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, SecretStr, Field

from app.schemas.usuarios import EmailInput, UsuarioResponse
from app.schemas.empresas import EmpresaResponse


class LoginRequest(EmailInput):
    email: EmailStr
    senha: SecretStr = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class RecoveryCodesResponse(BaseModel):
    recovery_batch_id: UUID
    recovery_codes: list[str]


class MfaActivationResponse(TokenResponse, RecoveryCodesResponse):
    pass


class RecoveryCodeRequest(BaseModel):
    codigo: SecretStr = Field(min_length=22, max_length=22)


class RecoveryAcknowledgement(BaseModel):
    recovery_batch_id: UUID


class MfaChallengeResponse(BaseModel):
    mfa_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    next_step: Literal["mfa_setup", "mfa_verify"]


class MfaSetupResponse(BaseModel):
    qr_code: str = Field(description="Imagem PNG como data URI para exibição ao usuário.")


class MfaCodeRequest(BaseModel):
    codigo: str = Field(pattern=r"^[0-9]{6}$", description="Código do autenticador, incluindo zeros à esquerda.")


class AuthError(BaseModel):
    detail: str


class CurrentUserResponse(UsuarioResponse):
    perfil: str | None
    empresas: list[EmpresaResponse]
