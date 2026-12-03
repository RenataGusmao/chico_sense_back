from base64 import b64encode
from io import BytesIO
from uuid import UUID

import pyotp
import qrcode
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from app.core.config import settings


def mfa_cipher() -> Fernet:
    key = settings.mfa_encryption_key
    if key is not None:
        try:
            return Fernet(key.get_secret_value())
        except ValueError:
            pass
    raise HTTPException(503, "Criptografia do MFA indisponivel.")


def create_secret(cipher: Fernet, user_id: UUID) -> str:
    return cipher.encrypt(user_id.bytes + pyotp.random_base32().encode()).decode()


def load_totp(cipher: Fernet, user_id: UUID, encrypted: str) -> pyotp.TOTP:
    try:
        value = cipher.decrypt(encrypted.encode())
        if value[:16] != user_id.bytes:
            raise InvalidToken
    except InvalidToken:
        raise HTTPException(503, "Configuracao do MFA indisponivel.") from None
    return pyotp.TOTP(value[16:].decode())


def qr_code_data_uri(totp: pyotp.TOTP, email: str) -> str:
    uri = totp.provisioning_uri(name=email, issuer_name="ChicoSense")
    buffer = BytesIO()
    qrcode.make(uri).save(buffer, format="PNG")
    return "data:image/png;base64," + b64encode(buffer.getvalue()).decode()
