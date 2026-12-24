"""Authentication routes: signup, login, and browser session logout."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import serialize_user
from app.core.config import Settings, get_settings
from app.core.security import (
    create_access_token,
    create_web_session_token,
    hash_password,
    verify_password,
)
from app.db.models import Profile, User
from app.db.session import get_db
from app.schemas.auth import AuthTokenResponse, LoginRequest, SignupRequest

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Dummy hash used when an email is not found so login timing stays uniform.
_DUMMY_PASSWORD_HASH = hash_password("not-a-real-user-password-timing-guard")


def _maybe_set_web_session_cookie(
    request: Request,
    response: Response,
    user_id: str,
    settings: Settings,
) -> None:
    """Issue an HttpOnly web_session cookie only for configured browser frontend origins."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin or origin != settings.resolved_frontend_origin():
        return

    web_token = create_web_session_token(user_id, settings=settings)
    response.set_cookie(
        key=settings.web_session_cookie_name,
        value=web_token,
        httponly=True,
        samesite="lax",
        secure=settings.resolved_cookie_secure(),
        path="/",
        max_age=settings.web_session_expire_minutes * 60,
    )


@router.post("/signup", response_model=AuthTokenResponse, status_code=status.HTTP_201_CREATED)
def signup(
    request: Request,
    response: Response,
    payload: SignupRequest,
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    """Register a new user account and profile, returning a Bearer JWT."""
    existing = db.scalar(select(User).where(User.email == payload.email))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    user = User(
        email=payload.email,
        password_hash=hash_password(payload.password),
        is_eval_user=False,
        profile=Profile(
            name=payload.name,
            city=payload.city,
            delivery_address=payload.address,
            diet=payload.diet,
            allergens=list(payload.allergens),
            default_budget=payload.default_budget,
        ),
    )

    try:
        db.add(user)
        db.commit()
        db.refresh(user)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from exc

    token = create_access_token(user.id, settings=settings)
    _maybe_set_web_session_cookie(request, response, user.id, settings)
    return AuthTokenResponse(token=token, user=serialize_user(user))


@router.post("/login", response_model=AuthTokenResponse)
def login(
    request: Request,
    response: Response,
    payload: LoginRequest,
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    """Authenticate an existing user with email and password, returning a Bearer JWT."""
    user = db.scalar(select(User).where(User.email == payload.email))
    if user is None:
        verify_password(payload.password, _DUMMY_PASSWORD_HASH)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = create_access_token(user.id, settings=settings)
    _maybe_set_web_session_cookie(request, response, user.id, settings)
    return AuthTokenResponse(token=token, user=serialize_user(user))


@router.post("/logout")
def logout(
    response: Response,
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    """Clear the HttpOnly browser web_session cookie with matching attributes."""
    response.delete_cookie(
        key=settings.web_session_cookie_name,
        path="/",
        samesite="lax",
        httponly=True,
        secure=settings.resolved_cookie_secure(),
    )
    return {"status": "logged_out"}
