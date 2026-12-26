"""Passwords, API keys, login tokens and the request principal."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass

import jwt

from .db import Tenant

ROLE_RANK = {"viewer": 0, "editor": 1, "admin": 2}
KEY_KINDS = ("SERVER", "CLIENT", "MANAGEMENT")


class AuthError(Exception):
    pass


class Forbidden(Exception):
    pass


@dataclass(frozen=True)
class Principal:
    actor: str
    org_id: int
    team_id: int
    role: str
    prod_approver: bool = False
    kind: str = "user"               # user | key | system
    environment: str | None = None   # set for API keys: they work in one environment only
    user_id: int | None = None

    @property
    def tenant(self) -> Tenant:
        return Tenant(self.org_id, self.team_id)

    def require(self, role: str) -> None:
        if ROLE_RANK.get(self.role, -1) < ROLE_RANK[role]:
            raise Forbidden(f"requires role {role}")

    def require_environment(self, environment: str) -> None:
        if self.environment is not None and self.environment != environment:
            raise Forbidden(f"key is scoped to environment {self.environment!r}")


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2 ** 14, r=8, p=1)
    return hmac.compare_digest(digest.hex(), digest_hex)


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def new_api_key(kind: str, environment: str) -> tuple[str, str, str]:
    """Returns (raw key shown once, display prefix, sha256 hash stored)."""
    if kind not in KEY_KINDS:
        raise ValueError(kind)
    raw = f"tr_{kind[:3].lower()}_{environment[:4]}_{secrets.token_urlsafe(24)}"
    return raw, raw[:16], hash_key(raw)


def bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def issue_token(*, user_id: int, email: str, org_id: int, team_id: int, role: str,
                prod_approver: bool, secret: str, ttl_s: int = 12 * 3600) -> str:
    now = int(time.time())
    return jwt.encode({"sub": str(user_id), "email": email, "org": org_id, "team": team_id,
                       "role": role, "approver": prod_approver, "iat": now, "exp": now + ttl_s},
                      secret, algorithm="HS256")


def principal_from_token(token: str, secret: str) -> Principal:
    try:
        c = jwt.decode(token, secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise AuthError(str(exc)) from exc
    return Principal(actor=f"user:{c['email']}", org_id=int(c["org"]), team_id=int(c["team"]),
                     role=c["role"], prod_approver=bool(c.get("approver")), user_id=int(c["sub"]))
