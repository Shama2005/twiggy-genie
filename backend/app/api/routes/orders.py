"""REST API routes for order preview, placement, human approval, tracking, cancel, and simulator."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_clock,
    get_current_user,
    get_web_session_user,
    reject_user_id_query_param,
    require_high_value_approval_user,
)
from app.core.config import Settings, get_settings
from app.db.models import User
from app.db.session import get_db
from app.schemas.orders import (
    OrderCancelRequest,
    OrderConfirmationViewResponse,
    OrderHighValueApprovalResponse,
    OrderHighValueApproveRequest,
    OrderListResponse,
    OrderPlaceRequest,
    OrderPreviewResponse,
    OrderResponse,
)
from app.services.order_approval import approve_high_value_confirmation, get_confirmation_view
from app.services.orders import (
    OrderConflictError,
    OrderNotFoundError,
    advance_order_status,
    cancel_order,
    create_order_preview,
    get_order,
    list_orders,
    place_order,
)

router = APIRouter(prefix="/api/orders", tags=["orders"])


def _handle_order_error(exc: Exception) -> HTTPException:
    if isinstance(exc, OrderNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, OrderConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    raise exc


# --- Static routes MUST be registered before dynamic /{order_id} routes ---


@router.post("/preview", response_model=OrderPreviewResponse)
def preview_order(
    request: Request,
    current_user: User = Depends(get_current_user),
    at_time: datetime = Depends(get_clock),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> OrderPreviewResponse:
    """Validate active cart and mint a confirmation (never mutates cart state)."""
    reject_user_id_query_param(request)
    user_id = current_user.id
    try:
        return create_order_preview(
            db,
            user_id=user_id,
            at_time=at_time,
            high_value_threshold_inr=settings.high_value_budget_threshold_inr,
            confirmation_ttl_seconds=settings.confirmation_ttl_seconds,
            frontend_origin=settings.resolved_frontend_origin(),
        )
    except (OrderNotFoundError, OrderConflictError) as exc:
        raise _handle_order_error(exc) from exc


@router.post("/place", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def place_order_endpoint(
    request: Request,
    payload: OrderPlaceRequest,
    current_user: User = Depends(get_current_user),
    at_time: datetime = Depends(get_clock),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Atomically consume a valid confirmation and place an immutable order snapshot."""
    reject_user_id_query_param(request)
    user_id = current_user.id
    try:
        order = place_order(
            db,
            user_id=user_id,
            confirmation_id=payload.confirmation_id,
            at_time=at_time,
            high_value_threshold_inr=settings.high_value_budget_threshold_inr,
        )
    except (OrderNotFoundError, OrderConflictError) as exc:
        raise _handle_order_error(exc) from exc
    return OrderResponse.model_validate(order)


@router.get("/confirmations/{confirmation_ref}", response_model=OrderConfirmationViewResponse)
def view_confirmation(
    confirmation_ref: str,
    request: Request,
    web_user: User = Depends(get_web_session_user),
    db: Session = Depends(get_db),
) -> OrderConfirmationViewResponse:
    """Return server-authoritative preview details for the browser approval page (cookie only)."""
    reject_user_id_query_param(request)
    user_id = web_user.id
    try:
        return get_confirmation_view(db, user_id=user_id, confirmation_ref=confirmation_ref)
    except (OrderNotFoundError, OrderConflictError) as exc:
        raise _handle_order_error(exc) from exc


@router.post("/confirm-high-value", response_model=OrderHighValueApprovalResponse)
def confirm_high_value(
    request: Request,
    payload: OrderHighValueApproveRequest,
    web_user: User = Depends(require_high_value_approval_user),
    at_time: datetime = Depends(get_clock),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> OrderHighValueApprovalResponse:
    """Approve an order above threshold (HttpOnly web_session cookie + Origin + CSRF header only)."""
    reject_user_id_query_param(request)
    user_id = web_user.id
    try:
        return approve_high_value_confirmation(
            db,
            user_id=user_id,
            confirmation_ref=payload.confirmation_ref,
            challenge=payload.challenge,
            at_time=at_time,
            high_value_threshold_inr=settings.high_value_budget_threshold_inr,
        )
    except (OrderNotFoundError, OrderConflictError) as exc:
        raise _handle_order_error(exc) from exc


# --- Order history, tracking, cancellation, and lifecycle simulator ---


@router.get("", response_model=OrderListResponse)
def list_user_orders(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderListResponse:
    """List only the authenticated user's orders, newest first."""
    reject_user_id_query_param(request)
    orders = list_orders(db, user_id=current_user.id)
    serialized = [OrderResponse.model_validate(o) for o in orders]
    return OrderListResponse(items=serialized, total=len(serialized))


@router.get("/{order_id}", response_model=OrderResponse)
def get_user_order(
    order_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Track a single authenticated user's order and its full status-event timeline."""
    reject_user_id_query_param(request)
    try:
        order = get_order(db, user_id=current_user.id, order_id=order_id)
    except (OrderNotFoundError, OrderConflictError) as exc:
        raise _handle_order_error(exc) from exc
    return OrderResponse.model_validate(order)


@router.post("/{order_id}/cancel", response_model=OrderResponse)
def cancel_user_order(
    order_id: str,
    request: Request,
    payload: OrderCancelRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Cancel an order from PLACED or ACCEPTED only (actor='user')."""
    reject_user_id_query_param(request)
    user_id = current_user.id
    reason = payload.reason if payload is not None else None
    try:
        order = cancel_order(db, user_id=user_id, order_id=order_id, reason=reason)
    except (OrderNotFoundError, OrderConflictError) as exc:
        raise _handle_order_error(exc) from exc
    return OrderResponse.model_validate(order)


@router.post("/{order_id}/advance", response_model=OrderResponse)
def advance_user_order(
    order_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Deterministic lifecycle simulator: advance an owned order one step (actor='simulator')."""
    reject_user_id_query_param(request)
    user_id = current_user.id
    try:
        order = advance_order_status(db, user_id=user_id, order_id=order_id)
    except (OrderNotFoundError, OrderConflictError) as exc:
        raise _handle_order_error(exc) from exc
    return OrderResponse.model_validate(order)
