"""Password hashing and JWT session tokens."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Optional

import bcrypt
import jwt

from .config import JWT_ALGORITHM, JWT_SECRET, JWT_TTL_HOURS

USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,40}$")
SLUG_RE = re.compile(r"^[a-z0-9-]{2,40}$")


# ─────────────────────────── passwords ───────────────────────────────────────

def hash_password(password: str) -> str:
    # bcrypt silently truncates at 72 bytes; refuse rather than hash a prefix
    if len(password.encode()) > 72:
        raise ValueError("Password must be 72 bytes or fewer.")
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except (ValueError, TypeError):
        return False


def password_problem(password: str) -> Optional[str]:
    """Return a human-readable reason the password is unacceptable, else None."""
    if len(password) < 8:
        return "Password must be at least 8 characters."
    if len(password.encode()) > 72:
        return "Password must be 72 bytes or fewer."
    if password.lower() in {"password", "12345678", "qwertyui", "admin123"}:
        return "That password is too common."
    return None


# ─────────────────────────── tokens ──────────────────────────────────────────

def create_token(*, user_id: str, org_id: str, role: str, username: str,
                 features: list[str]) -> tuple[str, int]:
    """Returns (jwt, seconds_until_expiry)."""
    ttl = dt.timedelta(hours=JWT_TTL_HOURS)
    now = dt.datetime.now(dt.timezone.utc)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "org": str(org_id),
        "role": role,
        "username": username,
        "features": features,
        "iat": int(now.timestamp()),
        "exp": int((now + ttl).timestamp()),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM), int(ttl.total_seconds())


def decode_token(token: str) -> Optional[dict]:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        return None
