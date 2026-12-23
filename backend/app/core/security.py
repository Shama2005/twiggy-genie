"""Password hashing (Argon2id via pwdlib) and JWT access-token helpers (PyJWT)."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from pwdlib import PasswordHash

from app.core.config import Settings, get_settings

# Argon2id is OWASP's recommended password hashing algorithm (and FastAPI's current default).
_password_hasher = PasswordHash.recommended()


class InvalidTokenError(ValueError):
    """Raised when a Bearer token is malformed, expired, unsigned, or has the wrong type."""


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id with a unique random salt."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against its stored Argon2id hash."""
    return _password_hasher.verify(plain_password, password_hash)


def create_access_token(
    user_id: str,
    *,
    settings: Settings | None = None,
    expires_delta: timedelta | None = None,
) -> str:
    """Issue a signed JWT access token bound to a single user ID."""
    cfg = settings or get_settings()
    now = datetime.now(timezone.utc)
    ttl = expires_delta if expires_delta is not None else timedelta(minutes=cfg.access_token_expire_minutes)

    payload: dict[str, Any] = {
        "sub": user_id,
        "jti": str(uuid.uuid4()),
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int((now + ttl).timestamp()),
    }
    return jwt.encode(
        payload,
        cfg.resolved_jwt_secret_key(),
        algorithm=cfg.resolved_jwt_algorithm(),
    )


def decode_access_token(token: str, *, settings: Settings | None = None) -> dict[str, Any]:
    """Decode and strictly validate a JWT access token."""
    cfg = settings or get_settings()
    try:
        payload = jwt.decode(
            token,
            cfg.resolved_jwt_secret_key(),
            algorithms=[cfg.resolved_jwt_algorithm()],
            options={"require": ["sub", "exp", "iat", "type"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidTokenError("Invalid or expired authentication token.") from exc

    if payload.get("type") != "access":
        raise InvalidTokenError("Unexpected token type.")

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise InvalidTokenError("Token subject is missing or invalid.")

    return payload
