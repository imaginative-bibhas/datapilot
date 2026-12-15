"""Authentication and authorisation for the DataPilot API.

  * Passwords: PBKDF2-SHA256 (Python standard library) with a random salt per user.
  * Sessions: a signed JWT returned by POST /auth/login, sent back as "Authorization: Bearer <token>".
  * Roles: viewer (chat, read, draft tickets) and approver (can also approve/reject tickets).
  * Identity for approvals comes from the token, never from the request body - this closes the
    "anyone can type any name" gap of the Phase 5 command-line tool.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
import psycopg
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from datapilot.config import settings

PBKDF2_ITERATIONS = 310_000
ROLES = ("viewer", "approver")


@dataclass(frozen=True)
class User:
    username: str
    display_name: str
    role: str

    @property
    def can_approve(self) -> bool:
        return self.role == "approver"


# ---------------------------------------------------------------- password hashing
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _algo, iterations, salt_b64, digest_b64 = stored.split("$")
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt_b64), int(iterations))
        return hmac.compare_digest(digest, base64.b64decode(digest_b64))  # constant-time comparison
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------- user store
class UserStore:
    """Users in app.users (admin connection; agent roles cannot read this table)."""

    def __init__(self, url: str | None = None):
        self.url = url or settings.database_url

    def authenticate(self, username: str, password: str) -> User | None:
        with psycopg.connect(self.url) as conn:
            row = conn.execute("SELECT username, display_name, role, password_hash FROM app.users "
                               "WHERE username = %s AND is_active", (username,)).fetchone()
        if row is None:
            verify_password(password, hash_password("timing-equaliser"))  # same work for unknown users
            return None
        return User(row[0], row[1], row[2]) if verify_password(password, row[3]) else None

    def get(self, username: str) -> User | None:
        with psycopg.connect(self.url) as conn:
            row = conn.execute("SELECT username, display_name, role FROM app.users WHERE username = %s AND is_active",
                               (username,)).fetchone()
        return User(*row) if row else None

    def upsert(self, username: str, display_name: str, password: str, role: str) -> None:
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        with psycopg.connect(self.url) as conn:
            conn.execute("""INSERT INTO app.users (username, display_name, password_hash, role)
                            VALUES (%s, %s, %s, %s)
                            ON CONFLICT (username) DO UPDATE SET display_name = EXCLUDED.display_name,
                                password_hash = EXCLUDED.password_hash, role = EXCLUDED.role, is_active = true""",
                         (username, display_name, hash_password(password), role))


# ---------------------------------------------------------------- tokens
def _secret() -> str:
    if len(settings.app_secret_key) < 32:
        raise RuntimeError("APP_SECRET_KEY is missing or too short - run scripts/setup_phase6.py")
    return settings.app_secret_key


def create_token(user: User, ttl_minutes: int | None = None) -> str:
    now = datetime.now(UTC)
    claims = {"sub": user.username, "name": user.display_name, "role": user.role, "iat": now,
              "exp": now + timedelta(minutes=ttl_minutes or settings.token_ttl_minutes)}
    return jwt.encode(claims, _secret(), algorithm="HS256")


def decode_token(token: str) -> User:
    claims = jwt.decode(token, _secret(), algorithms=["HS256"])  # verifies signature and expiry
    return User(claims["sub"], claims["name"], claims["role"])


bearer = HTTPBearer(auto_error=False)


def current_user(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login required", headers={"WWW-Authenticate": "Bearer"})
    try:
        return decode_token(credentials.credentials)
    except jwt.ExpiredSignatureError as err:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired, log in again") from err
    except jwt.InvalidTokenError as err:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token") from err


def require_approver(user: Annotated[User, Depends(current_user)]) -> User:
    if not user.can_approve:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only approvers can approve or reject tickets")
    return user
