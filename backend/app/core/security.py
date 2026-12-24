"""Password hashing (Argon2id via pwdlib) and JWT access-token helpers (PyJWT)."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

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


def _encode_typed_token(
    user_id: str,
    *,
    token_type: Literal["access", "web_session"],
    ttl_minutes: int,
    settings: Settings | None = None,
    expires_delta: timedelta | None = None,
) -> str:
    cfg = settings or get_settings()
    now = datetime.now(timezone.utc)
    ttl = expires_delta if expires_delta is not None else timedelta(minutes=ttl_minutes)

    payload: dict[str, Any] = {
        "sub": user_id,
        "jti": str(uuid.uuid4()),
        "type": token_type,
        "iat": int(now.timestamp()),
        "exp": int((now + ttl).timestamp()),
    }
    return jwt.encode(
        payload,
        cfg.resolved_jwt_secret_key(),
        algorithm=cfg.resolved_jwt_algorithm(),
    )


def _decode_typed_token(
    token: str,
    *,
    expected_type: Literal["access", "web_session"],
    settings: Settings | None = None,
) -> dict[str, Any]:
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

    if payload.get("type") != expected_type:
        raise InvalidTokenError("Unexpected token type.")

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise InvalidTokenError("Token subject is missing or invalid.")

    return payload


def create_access_token(
    user_id: str,
    *,
    settings: Settings | None = None,
    expires_delta: timedelta | None = None,
) -> str:
    """Issue a signed JWT access token (`type='access'`) bound to a single user ID."""
    cfg = settings or get_settings()
    return _encode_typed_token(
        user_id,
        token_type="access",
        ttl_minutes=cfg.access_token_expire_minutes,
        settings=cfg,
        expires_delta=expires_delta,
    )


def decode_access_token(token: str, *, settings: Settings | None = None) -> dict[str, Any]:
    """Decode and strictly validate a JWT access token (`type='access'` only)."""
    return _decode_typed_token(token, expected_type="access", settings=settings)


def create_web_session_token(
    user_id: str,
    *,
    settings: Settings | None = None,
    expires_delta: timedelta | None = None,
) -> str:
    """Issue a signed browser web-session JWT (`type='web_session'`) for HttpOnly cookies."""
    cfg = settings or get_settings()
    return _encode_typed_token(
        user_id,
        token_type="web_session",
        ttl_minutes=cfg.web_session_expire_minutes,
        settings=cfg,
        expires_delta=expires_delta,
    )


def decode_web_session_token(token: str, *, settings: Settings | None = None) -> dict[str, Any]:
    """Decode and strictly validate a browser web-session JWT (`type='web_session'` only)."""
    return _decode_typed_token(token, expected_type="web_session", settings=settings)
