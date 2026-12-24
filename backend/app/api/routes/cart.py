"""Authenticated cart management and read-only order preview routes."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.api.deps import get_clock, get_current_user, reject_user_id_query_param
from app.core.config import Settings, get_settings
from app.db.models import User
from app.db.session import get_db
from app.schemas.commerce import (
    CartItemCreateRequest,
    CartItemUpdateRequest,
    CartPreviewResponse,
    CartResponse,
)
from app.services.cart import (
    CartConflictError,
    CartResourceNotFoundError,
    CartValidationError,
    add_item_to_cart,
    clear_active_cart,
    get_or_create_active_cart,
    preview_active_cart,
    remove_cart_item,
    update_cart_item_quantity,
)

router = APIRouter(prefix="/api/cart", tags=["cart"])


def _handle_cart_error(exc: Exception) -> HTTPException:
    if isinstance(exc, CartResourceNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, CartConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, CartValidationError):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))
    raise exc


@router.get("", response_model=CartResponse)
def get_cart(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Return the authenticated user's active cart (lazily creating an empty one if needed)."""
    reject_user_id_query_param(request)
    try:
        cart = get_or_create_active_cart(db, user_id=current_user.id)
    except (CartResourceNotFoundError, CartConflictError, CartValidationError) as exc:
        raise _handle_cart_error(exc) from exc
    return CartResponse.model_validate(cart)


@router.post("/items", response_model=CartResponse)
def add_cart_item(
    request: Request,
    payload: CartItemCreateRequest,
    current_user: User = Depends(get_current_user),
    at_time: datetime = Depends(get_clock),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Add a dish to the authenticated user's active cart (or increment quantity)."""
    reject_user_id_query_param(request)
    try:
        cart = add_item_to_cart(
            db,
            user_id=current_user.id,
            dish_id=payload.dish_id,
            quantity=payload.quantity,
            at_time=at_time,
        )
    except (CartResourceNotFoundError, CartConflictError, CartValidationError) as exc:
        raise _handle_cart_error(exc) from exc
    return CartResponse.model_validate(cart)


@router.patch("/items/{dish_id}", response_model=CartResponse)
def update_cart_item(
    dish_id: str,
    request: Request,
    payload: CartItemUpdateRequest,
    current_user: User = Depends(get_current_user),
    at_time: datetime = Depends(get_clock),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Update a dish's quantity (reductions always allowed; increases revalidated)."""
    reject_user_id_query_param(request)
    try:
        cart = update_cart_item_quantity(
            db,
            user_id=current_user.id,
            dish_id=dish_id,
            quantity=payload.quantity,
            at_time=at_time,
        )
    except (CartResourceNotFoundError, CartConflictError, CartValidationError) as exc:
        raise _handle_cart_error(exc) from exc
    return CartResponse.model_validate(cart)


@router.delete("/items/{dish_id}", response_model=CartResponse)
def delete_cart_item(
    dish_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Remove a dish from the authenticated user's active cart."""
    reject_user_id_query_param(request)
    try:
        cart = remove_cart_item(db, user_id=current_user.id, dish_id=dish_id)
    except (CartResourceNotFoundError, CartConflictError, CartValidationError) as exc:
        raise _handle_cart_error(exc) from exc
    return CartResponse.model_validate(cart)


@router.delete("", response_model=CartResponse)
def clear_cart(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartResponse:
    """Clear all items from the authenticated user's active cart."""
    reject_user_id_query_param(request)
    try:
        cart = clear_active_cart(db, user_id=current_user.id)
    except (CartResourceNotFoundError, CartConflictError, CartValidationError) as exc:
        raise _handle_cart_error(exc) from exc
    return CartResponse.model_validate(cart)


@router.post("/preview", response_model=CartPreviewResponse)
def preview_cart(
    request: Request,
    current_user: User = Depends(get_current_user),
    at_time: datetime = Depends(get_clock),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> CartPreviewResponse:
    """Produce a read-only validated preview without creating a cart, order, or token."""
    reject_user_id_query_param(request)
    return preview_active_cart(
        db,
        user_id=current_user.id,
        profile=current_user.profile,
        at_time=at_time,
        high_value_threshold_inr=settings.high_value_budget_threshold_inr,
    )
