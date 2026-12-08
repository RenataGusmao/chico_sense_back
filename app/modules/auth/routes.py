from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.api.deps import get_database_session, get_current_user
from app.models.usuario import Usuario
from app.modules.auth.schemas import (
    AuthError, CurrentUserResponse, LoginRequest, MfaActivationResponse, MfaChallengeResponse,
    MfaCodeRequest, MfaSetupResponse, RecoveryAcknowledgement, RecoveryCodeRequest,
    RecoveryCodesResponse, TokenResponse,
)
from app.modules.auth.rate_limit import request_origin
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
        "description": "Limite temporário de tentativas atingido.",
        "headers": {"Retry-After": {"schema": {"type": "integer"}, "description": "Espera em segundos."}},
    },
}


def get_mfa_token(credentials: HTTPAuthorizationCredentials | None = Depends(mfa_bearer)) -> str:
    if credentials is None:
        raise unauthorized()
    return credentials.credentials


@router.post("/login", response_model=MfaChallengeResponse, responses=code_errors,
             summary="Validar senha e iniciar o desafio MFA")
def login(data: LoginRequest, request: Request, response: Response, db: Session = Depends(get_database_session)):
    response.headers["Cache-Control"] = "no-store"
    return AuthService(db).login(data, request_origin(request))


@router.post("/mfa/setup", response_model=MfaSetupResponse, responses=auth_errors,
             summary="Gerar ou recuperar o QR Code da configuração pendente")
def setup_mfa(response: Response, token: str = Depends(get_mfa_token),
              db: Session = Depends(get_database_session)):
    response.headers["Cache-Control"] = "no-store"
    return AuthService(db).setup_mfa(token)


@router.post("/mfa/activate", response_model=MfaActivationResponse,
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


@router.post("/mfa/recovery", response_model=MfaChallengeResponse, responses=code_errors,
             summary="Consumir um código de recuperação e iniciar a reinscrição")
def recover_mfa(data: RecoveryCodeRequest, request: Request, response: Response,
                token: str = Depends(get_mfa_token), db: Session = Depends(get_database_session)):
    response.headers["Cache-Control"] = "no-store"
    return AuthService(db).recover(token, data.codigo.get_secret_value(), request_origin(request))


@router.post("/mfa/recovery-codes", response_model=RecoveryCodesResponse, responses=code_errors,
             summary="Emitir um novo conjunto de códigos com senha e TOTP")
def rotate_recovery_codes(data: MfaCodeRequest, response: Response, token: str = Depends(get_mfa_token),
                          db: Session = Depends(get_database_session)):
    response.headers["Cache-Control"] = "no-store"
    return AuthService(db).rotate_recovery_codes(token, data.codigo)


@router.post("/mfa/recovery-codes/ack", status_code=204,
             responses={**auth_errors, 409: {"model": AuthError, "description": "Lote não disponível."}},
             summary="Confirmar o armazenamento do conjunto de códigos")
def acknowledge_recovery_codes(data: RecoveryAcknowledgement, user: Usuario = Depends(get_current_user),
                               db: Session = Depends(get_database_session)):
    AuthService(db).acknowledge_recovery_codes(user.id, user.auth_version, data.recovery_batch_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/me", response_model=CurrentUserResponse)
def me(user: Usuario = Depends(get_current_user), db: Session = Depends(get_database_session)):
    return AuthService(db).describe(user)
