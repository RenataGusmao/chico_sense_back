import hmac
from datetime import datetime, timezone

import jwt
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import (
    DUMMY_HASH, MFA_TOKEN_SECONDS, create_access_token, create_mfa_token,
    decode_access_token, decode_mfa_token, mfa_password_binding, verify_password,
)
from app.models.usuario import Usuario
from app.modules.auth.mfa import create_secret, load_totp, mfa_cipher, qr_code_data_uri
from app.repositories.usuarios import UsuarioRepository
from app.repositories.empresas import EmpresaUsuarioRepository
from app.modules.auth.schemas import (
    CurrentUserResponse, LoginRequest, MfaChallengeResponse, MfaSetupResponse, TokenResponse,
)
from app.schemas.usuarios import UsuarioResponse

MFA_ATTEMPT_LIMIT = 5
MFA_ATTEMPT_WINDOW_SECONDS = 300

def unauthorized() -> HTTPException:
    return HTTPException(401, "Credenciais invalidas.", headers={"WWW-Authenticate": "Bearer"})


class AuthService:
    def __init__(self, db: Session):
        self.db = db
        self.users = UsuarioRepository(db)
        self.links = EmpresaUsuarioRepository(db)

    def login(self, data: LoginRequest) -> MfaChallengeResponse:
        user = self.users.by_email(str(data.email))
        valid = verify_password(data.senha.get_secret_value(), user.senha_hash if user and user.senha_hash else DUMMY_HASH)
        if not valid or not user or not user.ativo or not user.senha_hash:
            raise unauthorized()
        mfa_cipher()
        step = "mfa_verify" if user.mfa_enabled else "mfa_setup"
        try:
            token = create_mfa_token(user.id, step, user.senha_hash)
        except RuntimeError as exc:
            raise HTTPException(503, "Autenticacao nao configurada.") from exc
        return MfaChallengeResponse(mfa_token=token, next_step=step, expires_in=MFA_TOKEN_SECONDS)

    def _mfa_user(self, token: str, step: str) -> tuple[Usuario, datetime]:
        try:
            user_id, payload = decode_mfa_token(token, step)
            user = self.users.get_for_update(user_id)
            now = datetime.now(timezone.utc)
            binding = payload.get("pwd_binding")
            if (
                payload["exp"] <= now.timestamp()
                or user is None or not user.ativo or not user.senha_hash
                or not isinstance(binding, str)
                or not hmac.compare_digest(binding, mfa_password_binding(user.senha_hash))
                or user.mfa_enabled != (step == "mfa_verify")
            ):
                raise unauthorized()
        except jwt.InvalidTokenError as exc:
            raise unauthorized() from exc
        except RuntimeError as exc:
            raise HTTPException(503, "Autenticacao nao configurada.") from exc
        return user, now

    def setup_mfa(self, token: str) -> MfaSetupResponse:
        user, _ = self._mfa_user(token, "mfa_setup")
        cipher = mfa_cipher()
        if user.mfa_secret is None:
            user.mfa_secret = create_secret(cipher, user.id)
        totp = load_totp(cipher, user.id, user.mfa_secret)
        qr_code = qr_code_data_uri(totp, user.email)
        self.db.commit()
        return MfaSetupResponse(qr_code=qr_code)

    def confirm_mfa(self, token: str, code: str, *, activate: bool) -> TokenResponse:
        user, now = self._mfa_user(token, "mfa_setup" if activate else "mfa_verify")
        if user.mfa_secret is None:
            raise HTTPException(409 if activate else 503, "Configuracao do MFA indisponivel.")
        now_seconds = int(now.timestamp())
        reset_at = user.mfa_attempts_reset_at or 0
        if reset_at <= now_seconds:
            user.mfa_failed_attempts = 0
            reset_at = now_seconds + MFA_ATTEMPT_WINDOW_SECONDS
        if user.mfa_failed_attempts >= MFA_ATTEMPT_LIMIT:
            raise self._mfa_rate_limit(reset_at - now_seconds)

        totp = load_totp(mfa_cipher(), user.id, user.mfa_secret)
        counter = totp.timecode(now)
        fresh = user.mfa_last_counter is None or counter > user.mfa_last_counter
        if not fresh or not totp.verify(code, for_time=now):
            user.mfa_failed_attempts += 1
            user.mfa_attempts_reset_at = reset_at
            locked = user.mfa_failed_attempts >= MFA_ATTEMPT_LIMIT
            self.db.commit()
            if locked:
                raise self._mfa_rate_limit(reset_at - now_seconds)
            raise unauthorized()

        access_token = create_access_token(user.id)
        user.mfa_enabled = True
        user.mfa_last_counter = counter
        user.mfa_failed_attempts = 0
        user.mfa_attempts_reset_at = None
        self.db.commit()
        return TokenResponse(access_token=access_token, expires_in=settings.access_token_expire_minutes * 60)

    @staticmethod
    def _mfa_rate_limit(retry_after: int) -> HTTPException:
        return HTTPException(429, "Limite de tentativas do MFA atingido.",
                             headers={"Retry-After": str(retry_after)})

    def current_user(self, token: str):
        try:
            user_id = decode_access_token(token)
        except jwt.InvalidTokenError as exc:
            raise unauthorized() from exc
        except RuntimeError as exc:
            raise HTTPException(503, "Autenticacao nao configurada.") from exc
        user = self.users.get(user_id)
        if user is None or not user.ativo:
            raise unauthorized()
        return user

    def describe(self, user) -> CurrentUserResponse:
        return CurrentUserResponse(
            **UsuarioResponse.model_validate(user).model_dump(),
            perfil=user.perfil.nome if user.perfil else None,
            empresas=self.links.companies(user.id),
        )
