import hmac
from hashlib import sha256
from datetime import datetime, timezone
from secrets import token_urlsafe
from uuid import UUID, uuid4

import jwt
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import (
    DUMMY_HASH, MFA_TOKEN_SECONDS, create_access_token, create_mfa_token,
    decode_access_session, decode_mfa_token, mfa_password_binding, verify_password,
)
from app.models.auth import MfaRecoveryEvent
from app.models.usuario import Usuario
from app.modules.auth.mfa import create_secret, load_totp, mfa_cipher, qr_code_data_uri
from app.modules.auth.rate_limit import consume_attempt
from app.repositories.usuarios import UsuarioRepository
from app.repositories.empresas import EmpresaUsuarioRepository
from app.modules.auth.schemas import (
    CurrentUserResponse, LoginRequest, MfaActivationResponse, MfaChallengeResponse,
    MfaSetupResponse, RecoveryCodesResponse, TokenResponse,
)
from app.schemas.usuarios import UsuarioResponse

MFA_ATTEMPT_LIMIT = 5
MFA_ATTEMPT_WINDOW_SECONDS = 300
RECOVERY_CODES_COUNT = 10

def unauthorized() -> HTTPException:
    return HTTPException(401, "Credenciais invalidas.", headers={"WWW-Authenticate": "Bearer"})


class AuthService:
    def __init__(self, db: Session):
        self.db = db
        self.users = UsuarioRepository(db)
        self.links = EmpresaUsuarioRepository(db)

    def login(self, data: LoginRequest, origin: str) -> MfaChallengeResponse:
        consume_attempt(self.db, "login", str(data.email).strip().lower(), origin)
        user = self.users.by_email(str(data.email))
        valid = verify_password(data.senha.get_secret_value(), user.senha_hash if user and user.senha_hash else DUMMY_HASH)
        if not valid or not user or not user.ativo or not user.senha_hash:
            raise unauthorized()
        mfa_cipher()
        step = "mfa_verify" if user.mfa_enabled or user.mfa_recovery_pending else "mfa_setup"
        try:
            token = create_mfa_token(user.id, step, user.senha_hash, user.auth_version)
        except RuntimeError as exc:
            raise HTTPException(503, "Autenticacao nao configurada.") from exc
        return MfaChallengeResponse(mfa_token=token, next_step=step, expires_in=MFA_TOKEN_SECONDS)

    def _mfa_user(self, token: str, step: str, *, for_recovery: bool = False) -> tuple[Usuario, datetime]:
        try:
            purposes = ("mfa_setup", "mfa_reenroll") if step == "mfa_setup" else (step,)
            user_id, payload = decode_mfa_token(token, purposes)
            user = self.users.get_for_update(user_id)
            now = datetime.now(timezone.utc)
            binding = payload.get("pwd_binding")
            if (
                payload["exp"] <= now.timestamp()
                or user is None or not user.ativo or not user.senha_hash
                or not isinstance(binding, str)
                or not hmac.compare_digest(binding, mfa_password_binding(user.senha_hash))
                or payload.get("ver", 0) != user.auth_version
            ):
                raise unauthorized()
            if for_recovery:
                if not (user.mfa_enabled or user.mfa_recovery_pending):
                    raise unauthorized()
            elif (user.mfa_enabled != (step == "mfa_verify")
                  or user.mfa_recovery_pending != (payload["type"] == "mfa_reenroll")):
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

    def confirm_mfa(self, token: str, code: str, *, activate: bool) -> TokenResponse | MfaActivationResponse:
        user, now = self._mfa_user(token, "mfa_setup" if activate else "mfa_verify")
        self._confirm_totp(user, now, code, activate=activate)
        access_token = create_access_token(user.id, user.auth_version)
        response = TokenResponse(access_token=access_token, expires_in=settings.access_token_expire_minutes * 60)
        if activate:
            event = "recovery_completed" if user.mfa_recovery_pending else "codes_issued"
            user.mfa_recovery_pending = False
            user.mfa_enabled = True
            codes = self._issue_codes(user, event)
            response = MfaActivationResponse(**response.model_dump(), **codes.model_dump())
        self.db.commit()
        return response

    def _confirm_totp(self, user: Usuario, now: datetime, code: str, *, activate: bool = False) -> None:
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

        user.mfa_last_counter = counter
        user.mfa_failed_attempts = 0
        user.mfa_attempts_reset_at = None

    @staticmethod
    def _recovery_hash(code: str) -> str:
        # Each code has 128 bits of cryptographic randomness.
        return sha256(code.encode()).hexdigest()

    def _audit_recovery(self, user: Usuario, event: str) -> None:
        self.db.add(MfaRecoveryEvent(usuario_id=user.id, event=event))

    def _issue_codes(self, user: Usuario, event: str) -> RecoveryCodesResponse:
        codes = [token_urlsafe(16) for _ in range(RECOVERY_CODES_COUNT)]
        user.mfa_recovery_hashes = [self._recovery_hash(code) for code in codes]
        user.mfa_recovery_batch = uuid4()
        user.mfa_recovery_acknowledged = False
        self._audit_recovery(user, event)
        return RecoveryCodesResponse(recovery_batch_id=user.mfa_recovery_batch, recovery_codes=codes)

    def rotate_recovery_codes(self, token: str, code: str) -> RecoveryCodesResponse:
        user, now = self._mfa_user(token, "mfa_verify")
        self._confirm_totp(user, now, code)
        result = self._issue_codes(user, "codes_rotated")
        self.db.commit()
        return result

    def acknowledge_recovery_codes(self, user_id: UUID, auth_version: int, batch_id: UUID) -> None:
        user = self.users.get_for_update(user_id)
        if user is None or not user.ativo or not user.mfa_enabled or user.auth_version != auth_version:
            raise unauthorized()
        if user.mfa_recovery_batch != batch_id:
            raise HTTPException(409, "Lote de codigos indisponivel.")
        if not user.mfa_recovery_acknowledged:
            user.mfa_recovery_acknowledged = True
            self._audit_recovery(user, "codes_acknowledged")
        self.db.commit()

    def recover(self, token: str, code: str, origin: str) -> MfaChallengeResponse:
        try:
            user_id, _ = decode_mfa_token(token, "mfa_verify")
            account = str(user_id)
        except jwt.InvalidTokenError:
            account = "invalid"
        except RuntimeError as exc:
            raise HTTPException(503, "Autenticacao nao configurada.") from exc
        consume_attempt(self.db, "recovery", account, origin)
        user, _ = self._mfa_user(token, "mfa_verify", for_recovery=True)
        digest = self._recovery_hash(code)
        hashes = user.mfa_recovery_hashes or []
        remaining = [stored for stored in hashes if not hmac.compare_digest(stored, digest)]
        if len(remaining) == len(hashes):
            self._audit_recovery(user, "recovery_denied")
            self.db.commit()
            raise unauthorized()

        mfa_cipher()
        user.mfa_recovery_hashes = remaining
        user.mfa_recovery_pending = True
        user.mfa_enabled = False
        user.mfa_secret = None
        user.mfa_last_counter = None
        user.mfa_failed_attempts = 0
        user.mfa_attempts_reset_at = None
        user.auth_version += 1
        reenrollment = create_mfa_token(user.id, "mfa_reenroll", user.senha_hash, user.auth_version)
        self._audit_recovery(user, "recovery_started")
        self.db.commit()
        return MfaChallengeResponse(mfa_token=reenrollment, next_step="mfa_setup", expires_in=MFA_TOKEN_SECONDS)

    @staticmethod
    def _mfa_rate_limit(retry_after: int) -> HTTPException:
        return HTTPException(429, "Limite de tentativas do MFA atingido.",
                             headers={"Retry-After": str(retry_after)})

    def current_user(self, token: str):
        try:
            user_id, auth_version = decode_access_session(token)
        except jwt.InvalidTokenError as exc:
            raise unauthorized() from exc
        except RuntimeError as exc:
            raise HTTPException(503, "Autenticacao nao configurada.") from exc
        user = self.users.get(user_id)
        if user is None or not user.ativo or user.mfa_recovery_pending or user.auth_version != auth_version:
            raise unauthorized()
        return user

    def describe(self, user) -> CurrentUserResponse:
        return CurrentUserResponse(
            **UsuarioResponse.model_validate(user).model_dump(),
            perfil=user.perfil.nome if user.perfil else None,
            empresas=self.links.companies(user.id),
        )
