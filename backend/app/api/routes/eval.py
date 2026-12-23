"""Evaluation token endpoint required by the Twiggy Genie challenge specification."""

import secrets
import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.security import create_access_token, hash_password
from app.db.models import Profile, User
from app.db.session import get_db
from app.schemas.auth import EvalTokenRequest, EvalTokenResponse

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.post("/token", response_model=EvalTokenResponse)
def issue_eval_token(payload: EvalTokenRequest, db: Session = Depends(get_db)) -> EvalTokenResponse:
    """Create a fresh isolated evaluation user/profile and return its Bearer token."""
    user_id = str(uuid.uuid4())
    # Random high-entropy unusable password hashed with Argon2id (never stored in plaintext).
    unusable_password_hash = hash_password(secrets.token_urlsafe(32))

    user = User(
        id=user_id,
        email=f"eval-{user_id}@eval.twiggy.local",
        password_hash=unusable_password_hash,
        is_eval_user=True,
        profile=Profile(
            name="Eval User",
            city=payload.city,
            delivery_address=payload.city,
            diet=payload.diet,
            allergens=list(payload.allergens),
            default_budget=payload.budget,
        ),
    )

    try:
        db.add(user)
        db.commit()
    except Exception:
        db.rollback()
        raise

    token = create_access_token(user.id)
    return EvalTokenResponse(token=token, user_id=user.id)
