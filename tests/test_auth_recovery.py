from datetime import timedelta
from hashlib import sha256
from ipaddress import ip_network
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from starlette.requests import Request

from app.core.config import settings
from app.models.auth import AuthAttempt, MfaRecoveryEvent
from app.modules.auth import rate_limit
from tests.test_auth_mfa import AUTH, bearer, clock, login, post_code, setup
from tests.test_auth_usuarios_empresas import PASSWORD, admin, client, company, db, headers, new_user


def enroll(client, user, clock):
    pending = bearer(login(client, user)["mfa_token"])
    _, totp = setup(client, user, pending)
    response = post_code(client, "activate", pending, totp.at(clock[0]))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json(), totp


def recover(client, challenge, code):
    return client.post(AUTH + "/mfa/recovery", headers=challenge, json={"codigo": code})


def test_admin_recovers_without_access_until_reenrollment(client, admin, db, clock):
    initial, old_totp = enroll(client, admin, clock)
    codes = initial["recovery_codes"]
    assert len(set(codes)) == 10 and all(len(code) == 22 for code in codes)
    assert admin.mfa_recovery_hashes == [sha256(code.encode()).hexdigest() for code in codes]
    old_access = bearer(initial["access_token"])
    assert recover(client, old_access, codes[0]).status_code == 401

    ack_url = AUTH + "/mfa/recovery-codes/ack"
    assert client.post(ack_url, headers=old_access, json={"recovery_batch_id": str(uuid4())}).status_code == 409
    for _ in range(2):
        assert client.post(ack_url, headers=old_access, json={"recovery_batch_id": initial["recovery_batch_id"]}).status_code == 204
    assert admin.mfa_recovery_acknowledged

    verify_token = bearer(login(client, admin)["mfa_token"])
    response = recover(client, verify_token, codes[0])
    assert response.status_code == 200
    recovery = response.json()
    assert set(recovery) == {"mfa_token", "token_type", "expires_in", "next_step"}
    assert recovery["next_step"] == "mfa_setup"
    assert admin.mfa_recovery_pending and not admin.mfa_enabled and admin.mfa_secret is None
    assert sha256(codes[0].encode()).hexdigest() not in admin.mfa_recovery_hashes
    assert client.get(AUTH + "/me", headers=old_access).status_code == 401
    assert client.get("/api/v1/usuarios", headers=old_access).status_code == 401
    assert recover(client, verify_token, codes[0]).status_code == 401

    fresh_login = login(client, admin)
    assert fresh_login["next_step"] == "mfa_verify"
    fresh_verify = bearer(fresh_login["mfa_token"])
    assert recover(client, fresh_verify, codes[0]).status_code == 401
    assert client.post(AUTH + "/mfa/setup", headers=fresh_verify).status_code == 401
    assert post_code(client, "verify", fresh_verify, old_totp.at(clock[0])).status_code == 401

    reenrollment = bearer(recovery["mfa_token"])
    assert client.get(AUTH + "/me", headers=reenrollment).status_code == 401
    assert post_code(client, "verify", reenrollment, old_totp.at(clock[0])).status_code == 401
    _, new_totp = setup(client, admin, reenrollment)
    assert new_totp.secret != old_totp.secret
    response = post_code(client, "activate", reenrollment, new_totp.at(clock[0]))
    assert response.status_code == 200
    renewed = response.json()
    assert not set(renewed["recovery_codes"]).intersection(codes)
    assert client.get(AUTH + "/me", headers=bearer(renewed["access_token"])).json()["perfil"] == "ADMIN"
    assert client.get(AUTH + "/me", headers=old_access).status_code == 401
    assert recover(client, bearer(login(client, admin)["mfa_token"]), codes[1]).status_code == 401
    events = db.scalars(select(MfaRecoveryEvent.event)).all()
    assert events.count("codes_acknowledged") == 1
    assert events.count("recovery_started") == events.count("recovery_completed") == 1


def test_codes_are_account_scoped_and_recovery_preserves_company_access(client, admin, db, clock):
    reader = new_user(db)
    own = company(client, admin, tipo="PRODUTOR")
    other = company(client, admin, tipo="CLIENTE")
    assert client.post(f"/api/v1/empresas/{own['id']}/usuarios/{reader.id}", headers=headers(admin)).status_code == 200
    admin_codes, _ = enroll(client, admin, clock)
    reader_codes, _ = enroll(client, reader, clock)
    challenge = bearer(login(client, reader)["mfa_token"])
    assert recover(client, challenge, admin_codes["recovery_codes"][0]).status_code == 401
    recovered = recover(client, challenge, reader_codes["recovery_codes"][0])
    assert recovered.status_code == 200
    temporary = bearer(recovered.json()["mfa_token"])
    _, totp = setup(client, reader, temporary)
    response = post_code(client, "activate", temporary, totp.at(clock[0]))
    assert response.status_code == 200
    access = bearer(response.json()["access_token"])
    assert client.get(f"/api/v1/empresas/{own['id']}", headers=access).status_code == 200
    assert client.get(f"/api/v1/empresas/{other['id']}", headers=access).status_code == 403
    assert client.get("/api/v1/usuarios", headers=access).status_code == 403


def test_totp_and_password_are_required_to_replace_recovery_codes(client, admin, clock):
    initial, totp = enroll(client, admin, clock)
    clock[0] += timedelta(seconds=30)
    url = AUTH + "/mfa/recovery-codes"
    challenge = bearer(login(client, admin)["mfa_token"])
    code = totp.at(clock[0])
    assert client.post(url, headers=bearer(initial["access_token"]), json={"codigo": code}).status_code == 401
    response = client.post(url, headers=challenge, json={"codigo": code})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"recovery_batch_id", "recovery_codes"}
    assert client.post(url, headers=challenge, json={"codigo": code}).status_code == 401
    assert recover(client, challenge, initial["recovery_codes"][0]).status_code == 401


def test_login_limit_uses_normalized_accounts_even_when_unknown(client, admin, db, monkeypatch):
    now = [125]
    monkeypatch.setattr(rate_limit, "_database_seconds", lambda _: now[0])
    for email in (admin.email, "unknown@example.com"):
        for _ in range(rate_limit.LIMITS["login"][2]):
            response = client.post(AUTH + "/login", json={"email": email.upper(), "senha": "wrong"})
            assert response.status_code == 401
        response = client.post(AUTH + "/login", headers={"X-Forwarded-For": "198.51.100.1"},
                               json={"email": email, "senha": "wrong"})
        assert response.status_code == 429 and response.headers["retry-after"] == "55"
    assert all("@" not in key and len(key) == 64 for key in db.scalars(select(AuthAttempt.key)))
    now[0] = 180
    assert client.post(AUTH + "/login", json={"email": admin.email, "senha": PASSWORD}).status_code == 200


def test_recovery_failures_have_a_separate_budget(client, admin, clock, monkeypatch):
    now = [125]
    monkeypatch.setattr(rate_limit, "_database_seconds", lambda _: now[0])
    initial, _ = enroll(client, admin, clock)
    challenge = bearer(login(client, admin)["mfa_token"])
    for _ in range(rate_limit.LIMITS["recovery"][2]):
        assert recover(client, challenge, token_urlsafe(16)).status_code == 401
    blocked = recover(client, challenge, initial["recovery_codes"][0])
    assert blocked.status_code == 429 and blocked.headers["retry-after"] == "55"
    assert login(client, admin)["next_step"] == "mfa_verify"
    now[0] = 180
    assert recover(client, challenge, initial["recovery_codes"][0]).status_code == 200


def test_proxy_origin_uses_only_the_trusted_suffix(monkeypatch):
    monkeypatch.setattr(settings, "auth_trusted_proxy_cidrs", [ip_network("10.0.0.0/24"), ip_network("192.0.2.0/24")])

    def request(peer, *forwarded):
        return Request({"type": "http", "client": (peer, 1234),
                        "headers": [(b"x-forwarded-for", value.encode()) for value in forwarded]})

    assert rate_limit.request_origin(request("198.51.100.5", "203.0.113.4")) == "198.51.100.5"
    assert rate_limit.request_origin(request("10.0.0.1", "forged, 203.0.113.4, 192.0.2.9")) == "203.0.113.4"
    assert rate_limit.request_origin(request("10.0.0.1", "203.0.113.4", "198.51.100.3")) == "trusted-proxy-unknown"
    assert rate_limit.request_origin(request("10.0.0.1", "bad, 192.0.2.9")) == "trusted-proxy-unknown"
    assert rate_limit.request_origin(request("10.0.0.1")) == "trusted-proxy-unknown"
    assert rate_limit.request_origin(request("2001:db8::9")) == "2001:db8::/64"


def test_login_budgets_cover_distributed_sources_and_many_accounts(db, monkeypatch):
    monkeypatch.setattr(rate_limit, "_database_seconds", lambda _: 125)
    monkeypatch.setitem(rate_limit.LIMITS, "login", (2, 2, 2))
    charge = rate_limit.consume_attempt
    charge(db, "login", "same@example.com", "198.51.100.1")
    charge(db, "login", "same@example.com", "198.51.100.2")
    with pytest.raises(HTTPException) as cross_origin:
        charge(db, "login", "same@example.com", "198.51.100.3")
    assert cross_origin.value.status_code == 429

    charge(db, "login", "a@example.com", "198.51.100.4")
    charge(db, "login", "b@example.com", "198.51.100.4")
    with pytest.raises(HTTPException) as cross_account:
        charge(db, "login", "c@example.com", "198.51.100.4")
    assert cross_account.value.status_code == 429
