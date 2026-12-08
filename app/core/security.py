from datetime import datetime, timedelta, timezone
import hmac
from uuid import UUID

import jwt
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError

from app.core.config import settings

password_hasher = PasswordHash.recommended()
DUMMY_HASH = password_hasher.hash("dummy-password-for-timing-only")
MFA_TOKEN_SECONDS = 300


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


get_password_hash = hash_password


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return password_hasher.verify(plain_password, hashed_password)
    except (ValueError, UnknownHashError):
        return False


def _signing_key() -> str:
    if settings.secret_key == "change-this-secret-key" or len(settings.secret_key.encode()) < 32:
        raise RuntimeError("Configure SECRET_KEY with at least 32 bytes before using authentication.")
    return settings.secret_key


def create_access_token(user_id: UUID, auth_version: int = 0) -> str:
    return _create_token(user_id, "chicosense-api", "access",
                         settings.access_token_expire_minutes * 60, amr=["pwd", "otp"], ver=auth_version)


def _create_token(user_id: UUID, audience: str, purpose: str, seconds: int, **claims) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": str(user_id), "iat": now, "exp": now + timedelta(seconds=seconds),
         "iss": "chicosense-api", "aud": audience, "type": purpose, **claims},
        _signing_key(), algorithm="HS256",
    )


def decode_access_token(token: str) -> UUID:
    return decode_access_session(token)[0]


def decode_access_session(token: str) -> tuple[UUID, int]:
    user_id, payload = _decode_token(token, "chicosense-api", "access")
    if payload.get("amr") != ["pwd", "otp"]:
        raise jwt.InvalidTokenError("MFA required")
    version = payload.get("ver", 0)
    if type(version) is not int or version < 0:
        raise jwt.InvalidTokenError("Invalid session version")
    return user_id, version


def mfa_password_binding(password_hash: str) -> str:
    return hmac.digest(_signing_key().encode(), ("mfa:" + password_hash).encode(), "sha256").hex()


def create_mfa_token(user_id: UUID, step: str, password_hash: str, auth_version: int = 0) -> str:
    return _create_token(user_id, "chicosense-mfa", step, MFA_TOKEN_SECONDS,
                         pwd_binding=mfa_password_binding(password_hash), ver=auth_version)


def decode_mfa_token(token: str, step: str | tuple[str, ...]) -> tuple[UUID, dict]:
    return _decode_token(token, "chicosense-mfa", step)


def _decode_token(token: str, audience: str, purpose: str | tuple[str, ...]) -> tuple[UUID, dict]:
    payload = jwt.decode(token, _signing_key(), algorithms=["HS256"],
                         audience=audience, issuer="chicosense-api",
                         options={"require": ["sub", "iat", "exp", "iss", "aud", "type"]})
    purposes = (purpose,) if isinstance(purpose, str) else purpose
    if payload["type"] not in purposes:
        raise jwt.InvalidTokenError("Invalid token type")
    try:
        return UUID(payload["sub"]), payload
    except (ValueError, TypeError, AttributeError) as exc:
        raise jwt.InvalidTokenError("Invalid subject") from exc
