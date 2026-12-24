"""Shared FastAPI dependencies for authentication, clock injection, and user serialization."""

from datetime import datetime

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import InvalidTokenError, decode_access_token, decode_web_session_token
from app.db.models import User
from app.db.session import get_db
from app.schemas.auth import ProfileResponse, UserResponse
from app.services.hours import now_ist

_bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized(detail: str = "Authentication required.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _resolve_user_from_token(token: str, db: Session) -> User:
    try:
        payload = decode_access_token(token)
    except InvalidTokenError as exc:
        raise _unauthorized(str(exc)) from exc

    user_id = payload["sub"]
    user = db.get(User, user_id)
    if user is None or user.profile is None:
        raise _unauthorized("User account not found.")

    return user


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Validate Bearer JWT and return the corresponding authenticated User row."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise _unauthorized("Missing Bearer authentication token.")

    return _resolve_user_from_token(credentials.credentials, db)


def get_optional_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User | None:
    """Allow anonymous browsing when Authorization is absent; reject any invalid header with 401.

    Inspects the raw Authorization header instead of relying on HTTPBearer(auto_error=False),
    because HTTPBearer silently returns None for non-Bearer schemes such as 'Basic ...'.
    """
    auth_header = request.headers.get("authorization")
    if auth_header is None:
        return None

    parts = auth_header.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise _unauthorized("Invalid Authorization header. Expected 'Bearer <token>'.")

    return _resolve_user_from_token(parts[1], db)


def get_web_session_user(
    request: Request,
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> User:
    """Authenticate strictly via the HttpOnly `web_session` cookie (no Bearer fallback).

    Rejects any request carrying an `Authorization` header with 403 so ordinary
    API/MCP Bearer credentials can never satisfy browser-only security gates.
    """
    if "authorization" in request.headers:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bearer access tokens cannot be used for this browser-only endpoint.",
        )

    cookie_token = request.cookies.get(settings.web_session_cookie_name)
    if not cookie_token:
        raise _unauthorized("Browser session cookie required.")

    try:
        payload = decode_web_session_token(cookie_token, settings=settings)
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or expired browser session.",
        ) from exc

    user = db.get(User, payload["sub"])
    if user is None or user.profile is None:
        raise _unauthorized("User account not found.")

    return user


def require_high_value_approval_user(
    request: Request,
    web_user: User = Depends(get_web_session_user),
    settings: Settings = Depends(get_settings),
) -> User:
    """Enforce HttpOnly web_session cookie + exact Origin + CSRF header for high-value approval."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    expected_origin = settings.resolved_frontend_origin()
    if origin != expected_origin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing Origin header for high-value approval.",
        )

    if request.headers.get("x-approval-action") != "confirm":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing or invalid X-Approval-Action header.",
        )

    return web_user


def get_clock() -> datetime:
    """Injectable timezone-aware IST clock dependency for deterministic tests."""
    return now_ist()


def reject_user_id_query_param(request: Request) -> None:
    """Explicitly reject undeclared `user_id` query parameters with HTTP 422."""
    if "user_id" in request.query_params:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Supplying 'user_id' as a query parameter is not permitted.",
        )


def serialize_user(user: User) -> UserResponse:
    """Convert an ORM User + Profile into a safe API response without password_hash."""
    profile = user.profile
    return UserResponse(
        id=user.id,
        email=user.email,
        is_eval_user=user.is_eval_user,
        created_at=user.created_at,
        profile=ProfileResponse(
            name=profile.name,
            city=profile.city,
            address=profile.delivery_address,
            diet=profile.diet,  # type: ignore[arg-type]
            allergens=list(profile.allergens),  # type: ignore[arg-type]
            default_budget=profile.default_budget,
            lat=profile.lat,
            lng=profile.lng,
            updated_at=profile.updated_at,
        ),
    )
