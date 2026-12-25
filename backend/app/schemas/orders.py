"""Strict Pydantic v2 schemas for Phase 3 orders, confirmations, and lifecycle events."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services.eta import ETABasis

OrderStatus = Literal[
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
    "CANCELLED",
]
OrderEventActor = Literal["system", "user", "simulator"]

CANCELLABLE_ORDER_STATUSES: frozenset[str] = frozenset({"PLACED", "ACCEPTED"})

ALLOWED_ORDER_TRANSITIONS: dict[str, frozenset[str]] = {
    "PLACED": frozenset({"ACCEPTED", "CANCELLED"}),
    "ACCEPTED": frozenset({"PREPARING", "CANCELLED"}),
    "PREPARING": frozenset({"OUT_FOR_DELIVERY"}),
    "OUT_FOR_DELIVERY": frozenset({"DELIVERED"}),
    "DELIVERED": frozenset(),
    "CANCELLED": frozenset(),
}


# --- Request schemas (strict, no server-controlled fields or AI approval booleans) ---


class OrderPlaceRequest(BaseModel):
    """Request body for placing an order from a previously previewed confirmation.

    Intentionally excludes any `confirm_high_value` boolean, `user_id`, or price fields.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    confirmation_id: str = Field(..., min_length=1, max_length=128)


class OrderHighValueApproveRequest(BaseModel):
    """Request body for interactive browser approval of an order above the threshold.

    Uses the non-secret `confirmation_ref` UUID (never the raw `cnf_...` placement token).
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    confirmation_ref: str = Field(..., min_length=1, max_length=64)
    challenge: str = Field(..., min_length=1, max_length=128)


class OrderCancelRequest(BaseModel):
    """Optional cancellation payload (allowed only from PLACED or ACCEPTED)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str | None = Field(default=None, max_length=300)


# --- Public response schemas (explicit fields; never expose token/challenge hashes) ---


class OrderPreviewItemResponse(BaseModel):
    """Validated preview line item used to build the confirmation snapshot."""

    model_config = ConfigDict(extra="forbid")

    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int


class OrderPreviewResponse(BaseModel):
    """Public response contract for order validation and confirmation creation."""

    model_config = ConfigDict(extra="forbid")

    cart_id: str | None
    cart_version: int | None
    restaurant_id: str | None
    items: list[OrderPreviewItemResponse]
    subtotal: int
    total: int
    delivery_address: str
    delivery_city: str
    eta_minutes: int | None
    eta_basis: ETABasis | None
    default_budget: float | None = None
    exceeds_default_budget: bool = False
    requires_extra_confirmation: bool
    confirmation_id: str | None = None
    confirmation_ref: str | None = None
    expires_at: datetime | None = None
    approval_url: str | None = None
    warnings: list[str]
    validation_errors: list[str]


class OrderConfirmationViewResponse(BaseModel):
    """Server-authoritative confirmation summary shown on the browser approval page."""

    model_config = ConfigDict(extra="forbid")

    confirmation_ref: str
    cart_id: str
    cart_version: int
    restaurant_id: str
    items: list[OrderPreviewItemResponse]
    subtotal: int
    total: int
    delivery_address: str
    delivery_city: str
    eta_minutes: int | None
    eta_basis: str | None
    requires_extra_confirmation: bool
    high_value_approved_at: datetime | None
    expires_at: datetime
    warnings: list[str]


class OrderHighValueApprovalResponse(BaseModel):
    """Confirmation metadata returned after explicit human approval of a high-value order."""

    model_config = ConfigDict(extra="forbid")

    confirmation_ref: str
    high_value_approved_at: datetime
    expires_at: datetime


class OrderItemResponse(BaseModel):
    """ORM-backed immutable order line-item snapshot."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    order_id: str
    dish_id: str
    dish_name_snapshot: str
    unit_price_snapshot: int
    quantity: int
    line_total: int
    created_at: datetime


class OrderStatusEventResponse(BaseModel):
    """ORM-backed lifecycle transition history entry."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    order_id: str
    previous_status: OrderStatus | None
    new_status: OrderStatus
    actor: OrderEventActor
    note: str | None
    created_at: datetime


class OrderResponse(BaseModel):
    """ORM-backed public order view (excludes user_id and internal security fields)."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    restaurant_id: str
    source_cart_id: str | None
    status: OrderStatus
    subtotal: int
    total: int
    eta_minutes: int | None
    eta_basis: str | None
    delivery_address_snapshot: str
    delivery_city_snapshot: str
    cancelled_at: datetime | None
    cancellation_reason: str | None
    items: list[OrderItemResponse]
    status_events: list[OrderStatusEventResponse]
    created_at: datetime
    updated_at: datetime


class OrderListResponse(BaseModel):
    """Response envelope listing the authenticated user's orders."""

    model_config = ConfigDict(extra="forbid")

    items: list[OrderResponse]
    total: int
