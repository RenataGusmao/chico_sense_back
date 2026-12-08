from base64 import b64decode
from datetime import datetime, timedelta, timezone
from io import BytesIO

import jwt
import pytest
from PIL import Image
from pydantic import SecretStr

from app.core.config import settings
from app.core.security import decode_access_token, hash_password
from app.modules.auth import service
from app.modules.auth.mfa import load_totp, mfa_cipher
from tests.test_auth_usuarios_empresas import PASSWORD, admin, client, db, headers, new_user

AUTH = "/api/v1/auth"


@pytest.fixture
def clock(monkeypatch):
    current = [datetime.now(timezone.utc)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return current[0].astimezone(tz)

    monkeypatch.setattr(service, "datetime", Clock)
    return current


def login(client, user):
    response = client.post(AUTH + "/login", json={"email": user.email, "senha": PASSWORD})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["expires_in"] == 300
    assert "access_token" not in response.json()
    return response.json()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def setup(client, user, challenge):
    response = client.post(AUTH + "/mfa/setup", headers=challenge)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert set(response.json()) == {"qr_code"}
    return response.json()["qr_code"], load_totp(mfa_cipher(), user.id, user.mfa_secret)


def post_code(client, endpoint, challenge, code):
    return client.post(AUTH + "/mfa/" + endpoint, headers=challenge, json={"codigo": code})


def test_enrollment_and_subsequent_login(client, admin, db, clock):
    pending = login(client, admin)
    assert pending["next_step"] == "mfa_setup"
    challenge = bearer(pending["mfa_token"])
    assert client.get(AUTH + "/me", headers=challenge).status_code == 401
    assert client.get("/api/v1/usuarios", headers=challenge).status_code == 401
    assert post_code(client, "activate", challenge, "000000").status_code == 409
    assert post_code(client, "verify", challenge, "000000").status_code == 401

    qr, totp = setup(client, admin, challenge)
    assert not admin.mfa_enabled
    assert admin.mfa_secret != totp.secret
    assert totp.secret not in qr
    assert qr.startswith("data:image/png;base64,")
    with Image.open(BytesIO(b64decode(qr.split(",", 1)[1], validate=True))) as img:
        assert img.format == "PNG"
        img.verify()
    assert setup(client, admin, challenge)[0] == qr

    other = new_user(db)
    other_qr, other_totp = setup(client, other, bearer(login(client, other)["mfa_token"]))
    assert other_qr != qr
    assert other_totp.secret != totp.secret

    initial_code = totp.at(clock[0])
    confirmed = post_code(client, "activate", challenge, initial_code)
    assert confirmed.status_code == 200
    access = confirmed.json()["access_token"]
    assert decode_access_token(access) == admin.id
    assert admin.mfa_enabled
    assert client.get(AUTH + "/me", headers=bearer(access)).json()["perfil"] == "ADMIN"
    assert client.post(AUTH + "/mfa/setup", headers=challenge).status_code == 401
    assert post_code(client, "activate", challenge, initial_code).status_code == 401

    pending = login(client, admin)
    assert pending["next_step"] == "mfa_verify"
    challenge = bearer(pending["mfa_token"])
    assert client.post(AUTH + "/mfa/setup", headers=challenge).status_code == 401
    assert client.post(AUTH + "/mfa/setup", headers=bearer(access)).status_code == 401
    assert post_code(client, "verify", challenge, initial_code).status_code == 401
    clock[0] += timedelta(seconds=30)
    code = totp.at(clock[0])
    verified = post_code(client, "verify", challenge, code)
    assert verified.status_code == 200
    assert decode_access_token(verified.json()["access_token"]) == admin.id
    assert post_code(client, "verify", bearer(login(client, admin)["mfa_token"]), code).status_code == 401


def test_invalid_expired_and_rate_limited_codes(client, admin, clock):
    challenge = bearer(login(client, admin)["mfa_token"])
    _, totp = setup(client, admin, challenge)
    current = totp.at(clock[0])
    incorrect = f"{(int(current) + 1) % 1000000:06d}"
    while (expired := totp.at(clock[0] - timedelta(seconds=30))) == current:
        clock[0] += timedelta(seconds=30)
        current = totp.at(clock[0])
        incorrect = f"{(int(current) + 1) % 1000000:06d}"
    assert post_code(client, "activate", challenge, "abc123").status_code == 422
    assert post_code(client, "activate", challenge, expired).status_code == 401
    for _ in range(3):
        assert post_code(client, "activate", challenge, incorrect).status_code == 401
    # A fresh password challenge must not reset the account's attempts.
    challenge = bearer(login(client, admin)["mfa_token"])
    limited = post_code(client, "activate", challenge, incorrect)
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "300"
    assert post_code(client, "activate", challenge, current).status_code == 429
    clock[0] += timedelta(seconds=300)
    # Re-sign this fixture's challenge with an expiration relative to the advanced service clock.
    token = login(client, admin)["mfa_token"]
    payload = jwt.decode(token, options={"verify_signature": False})
    payload["exp"] = int(clock[0].timestamp()) + 300
    challenge = bearer(jwt.encode(payload, settings.secret_key, algorithm="HS256"))
    assert post_code(client, "activate", challenge, totp.at(clock[0])).status_code == 200


def test_expired_challenge_password_change_and_legacy_token(client, admin, db):
    token = login(client, admin)["mfa_token"]
    payload = jwt.decode(token, options={"verify_signature": False})
    expired = jwt.encode({**payload, "exp": 1}, settings.secret_key, algorithm="HS256")
    assert client.post(AUTH + "/mfa/setup", headers=bearer(expired)).status_code == 401
    legacy = jwt.encode(
        {**payload, "aud": "chicosense-api", "type": "access"},
        settings.secret_key, algorithm="HS256",
    )
    assert client.get(AUTH + "/me", headers=bearer(legacy)).status_code == 401
    admin.senha_hash = hash_password("different-test-password")
    db.commit()
    assert client.post(AUTH + "/mfa/setup", headers=bearer(token)).status_code == 401


def test_invalid_encryption_key(client, admin, monkeypatch):
    monkeypatch.setattr(settings, "mfa_encryption_key", SecretStr("invalid-fernet-test-key"))
    response = client.post(AUTH + "/login", json={"email": admin.email, "senha": PASSWORD})
    assert response.status_code == 503
    assert "invalid-fernet-test-key" not in response.text


def test_missing_encryption_key(client, admin, monkeypatch):
    monkeypatch.setattr(settings, "mfa_encryption_key", None)
    response = client.post(AUTH + "/login", json={"email": admin.email, "senha": PASSWORD})
    assert response.status_code == 503
    assert response.json() == {"detail": "Criptografia do MFA indisponivel."}


@pytest.mark.parametrize("enrolled", [False, True])
def test_password_reset_only_invalidates_pending_enrollment(client, admin, db, clock, enrolled):
    user = new_user(db)
    challenge = bearer(login(client, user)["mfa_token"])
    _, totp = setup(client, user, challenge)
    previous_secret = user.mfa_secret
    if enrolled:
        assert post_code(client, "activate", challenge, totp.at(clock[0])).status_code == 200

    new_password = "a-different-test-password"
    response = client.patch(f"/api/v1/usuarios/{user.id}", headers=headers(admin), json={"senha": new_password})
    assert response.status_code == 200
    assert client.post(AUTH + "/mfa/setup", headers=challenge).status_code == 401
    assert client.post(AUTH + "/login", json={"email": user.email, "senha": PASSWORD}).status_code == 401

    pending = client.post(AUTH + "/login", json={"email": user.email, "senha": new_password}).json()
    challenge = bearer(pending["mfa_token"])
    if enrolled:
        assert user.mfa_secret == previous_secret
        assert pending["next_step"] == "mfa_verify"
        clock[0] += timedelta(seconds=30)
        assert post_code(client, "verify", challenge, totp.at(clock[0])).status_code == 200
    else:
        assert user.mfa_secret is None
        assert pending["next_step"] == "mfa_setup"
        assert post_code(client, "activate", challenge, totp.at(clock[0])).status_code == 409
        _, replacement = setup(client, user, challenge)
        assert replacement.secret != totp.secret
