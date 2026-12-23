"""Authenticated profile routes: strictly scoped to the token's user."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, serialize_user
from app.db.models import User
from app.db.session import get_db
from app.schemas.auth import ProfileUpdateRequest, UserResponse

router = APIRouter(prefix="/api/profile", tags=["profile"])

_NON_NULLABLE_FIELDS = frozenset({"name", "address", "city", "diet", "allergens", "default_budget"})


@router.get("", response_model=UserResponse)
def get_profile(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Retrieve the authenticated user's account and profile."""
    return serialize_user(current_user)


@router.patch("", response_model=UserResponse)
def update_profile(
    payload: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserResponse:
    """Partially update only the authenticated user's own profile."""
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        return serialize_user(current_user)

    for field in _NON_NULLABLE_FIELDS:
        if field in updates and updates[field] is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Field '{field}' cannot be null.",
            )

    profile = current_user.profile
    if "name" in updates:
        profile.name = updates["name"]
    if "city" in updates:
        profile.city = updates["city"]
    if "address" in updates:
        profile.delivery_address = updates["address"]
    if "diet" in updates:
        profile.diet = updates["diet"]
    if "allergens" in updates:
        profile.allergens = list(updates["allergens"])
    if "default_budget" in updates:
        profile.default_budget = updates["default_budget"]
    if "lat" in updates:
        profile.lat = updates["lat"]
    if "lng" in updates:
        profile.lng = updates["lng"]

    try:
        db.commit()
        db.refresh(current_user)
    except Exception:
        db.rollback()
        raise

    return serialize_user(current_user)
