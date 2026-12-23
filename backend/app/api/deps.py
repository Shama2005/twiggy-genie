"""Shared FastAPI dependencies for authentication and user serialization."""

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.security import InvalidTokenError, decode_access_token
from app.db.models import User
from app.db.session import get_db
from app.schemas.auth import ProfileResponse, UserResponse

_bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized(detail: str = "Authentication required.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Validate Bearer JWT and return the corresponding authenticated User row."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise _unauthorized("Missing Bearer authentication token.")

    try:
        payload = decode_access_token(credentials.credentials)
    except InvalidTokenError as exc:
        raise _unauthorized(str(exc)) from exc

    user_id = payload["sub"]
    user = db.get(User, user_id)
    if user is None or user.profile is None:
        raise _unauthorized("User account not found.")

    return user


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
