import hmac
from ipaddress import IPv6Address, ip_address, ip_network
from secrets import randbelow

from fastapi import HTTPException, Request
from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.auth import AuthAttempt


WINDOW_SECONDS = 60
LIMITS = {"login": (60, 18, 8), "recovery": (30, 10, 5)}


def _address(value: str):
    address = ip_address(value)
    if isinstance(address, IPv6Address):
        return address.ipv4_mapped or address
    return address


def _bucket_for_ip(address) -> str:
    if isinstance(address, IPv6Address):
        return str(ip_network((address, 64), strict=False))
    return str(address)


def request_origin(request: Request) -> str:
    try:
        peer = _address(request.client.host if request.client else "")
    except ValueError:
        return "unknown"

    networks = settings.auth_trusted_proxy_cidrs
    if not any(peer in network for network in networks):
        return _bucket_for_ip(peer)

    chain = request.headers.getlist("x-forwarded-for")
    if len(chain) != 1:
        return "trusted-proxy-unknown"
    forwarded = chain[0]
    if len(forwarded) > 1024 or forwarded.count(",") >= 16:
        return "trusted-proxy-unknown"
    for value in reversed(forwarded.split(",")):
        try:
            hop = _address(value.strip())
        except ValueError:
            return "trusted-proxy-unknown"
        if not any(hop in network for network in networks):
            return _bucket_for_ip(hop)
    return "trusted-proxy-unknown"


def _database_seconds(db: Session) -> int:
    clock = (func.extract("epoch", func.now()) if db.get_bind().dialect.name == "postgresql"
             else func.strftime("%s", "now"))
    return int(db.scalar(select(clock)))


def consume_attempt(db: Session, operation: str, account: str, origin: str) -> None:
    """Reserve a budget before checking credentials, with one shared database clock."""
    now = _database_seconds(db)
    start = now - now % WINDOW_SECONDS
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert

    # Always acquire rows in origin/account/pair order. Stop before creating new
    # account rows when a single source has already exhausted its global budget.
    keys = (("origin", origin), ("account", account), ("pair", f"{origin}|{account}"))
    for (scope, value), limit in zip(keys, LIMITS[operation], strict=True):
        key = hmac.digest(settings.secret_key.encode(), f"auth-rate:{operation}:{scope}:{value}".encode(), "sha256").hex()
        statement = insert(AuthAttempt).values(key=key, window_start=start, attempts=1)
        expired = AuthAttempt.window_start < start
        reservation = statement.on_conflict_do_update(
            index_elements=[AuthAttempt.key],
            set_={"window_start": start,
                  "attempts": case((expired, 1), else_=AuthAttempt.attempts + 1)},
            where=or_(expired, (AuthAttempt.window_start == start) & (AuthAttempt.attempts < limit)),
        ).returning(AuthAttempt.attempts)
        if db.scalar(reservation) is None:
            db.commit()
            raise HTTPException(429, "Muitas tentativas. Tente novamente em instantes.", headers={
                "Retry-After": str(start + WINDOW_SECONDS - now), "Cache-Control": "no-store",
            })
    db.commit()

    if randbelow(256) == 0:
        # Cleanup runs after releasing the budget locks to avoid an inverted lock order.
        db.execute(delete(AuthAttempt).where(AuthAttempt.window_start < start - 600))
        db.commit()
