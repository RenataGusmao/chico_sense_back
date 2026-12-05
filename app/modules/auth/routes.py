from fastapi import APIRouter, Depends, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.api.deps import get_database_session, get_current_user
from app.models.usuario import Usuario
from app.modules.auth.schemas import (
    AuthError, CurrentUserResponse, LoginRequest, MfaChallengeResponse,
    MfaCodeRequest, MfaSetupResponse, TokenResponse,
)
from app.modules.auth.service import AuthService, unauthorized

router = APIRouter(prefix="/api/v1/auth", tags=["Auth"])
mfa_bearer = HTTPBearer(
    scheme_name="MfaBearer", description="Token temporário retornado pelo login.", auto_error=False,
)
auth_errors = {
    401: {"model": AuthError, "description": "Credenciais, desafio ou código inválido, expirado ou reutilizado."},
    503: {"model": AuthError, "description": "Configuração da autenticação indisponível."},
}
code_errors = {
    **auth_errors,
    429: {
        "model": AuthError,
        "description": "Limite de tentativas por usuário atingido.",
        "headers": {"Retry-After": {"schema": {"type": "integer"}, "description": "Espera em segundos."}},
    },
}


def get_mfa_token(credentials: HTTPAuthorizationCredentials | None = Depends(mfa_bearer)) -> str:
    if credentials is None:
        raise unauthorized()
    return credentials.credentials


@router.post("/login", response_model=MfaChallengeResponse, responses=auth_errors,
             summary="Validar senha e iniciar o desafio MFA")
def login(data: LoginRequest, response: Response, db: Session = Depends(get_database_session)):
    response.headers["Cache-Control"] = "no-store"
    return AuthService(db).login(data)


@router.post("/mfa/setup", response_model=MfaSetupResponse, responses=auth_errors,
             summary="Gerar ou recuperar o QR Code da configuração pendente")
def setup_mfa(response: Response, token: str = Depends(get_mfa_token),
              db: Session = Depends(get_database_session)):
    response.headers["Cache-Control"] = "no-store"
    return AuthService(db).setup_mfa(token)


@router.post("/mfa/activate", response_model=TokenResponse,
             responses={**code_errors, 409: {"model": AuthError, "description": "Gere o QR Code primeiro."}},
             summary="Ativar o MFA e emitir o JWT de acesso")
def activate_mfa(data: MfaCodeRequest, response: Response, token: str = Depends(get_mfa_token),
                 db: Session = Depends(get_database_session)):
    response.headers["Cache-Control"] = "no-store"
    return AuthService(db).confirm_mfa(token, data.codigo, activate=True)


@router.post("/mfa/verify", response_model=TokenResponse, responses=code_errors,
             summary="Validar o segundo fator e emitir o JWT de acesso")
def verify_mfa(data: MfaCodeRequest, response: Response, token: str = Depends(get_mfa_token),
               db: Session = Depends(get_database_session)):
    response.headers["Cache-Control"] = "no-store"
    return AuthService(db).confirm_mfa(token, data.codigo, activate=False)


@router.get("/me", response_model=CurrentUserResponse)
def me(user: Usuario = Depends(get_current_user), db: Session = Depends(get_database_session)):
    return AuthService(db).describe(user)
