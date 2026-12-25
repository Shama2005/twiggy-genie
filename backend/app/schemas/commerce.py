"""Strict Pydantic v2 schemas for Phase 2B carts and cart previews."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.services.eta import ETABasis

MIN_CART_ITEM_QUANTITY = 1
MAX_CART_ITEM_QUANTITY = 50

CartStatus = Literal["ACTIVE", "ORDERED", "CLEARED"]


class CartItemCreateRequest(BaseModel):
    """Request body for adding a dish to the authenticated user's cart.

    Never accepts `user_id`, `cart_id`, or `price` (all resolved server-side).
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    dish_id: str = Field(..., min_length=1, max_length=16)
    quantity: StrictInt = Field(
        default=1,
        ge=MIN_CART_ITEM_QUANTITY,
        le=MAX_CART_ITEM_QUANTITY,
    )


class CartItemUpdateRequest(BaseModel):
    """Request body for updating a dish's quantity in the authenticated user's cart."""

    model_config = ConfigDict(extra="forbid")

    quantity: StrictInt = Field(
        ...,
        ge=MIN_CART_ITEM_QUANTITY,
        le=MAX_CART_ITEM_QUANTITY,
    )


class CartItemResponse(BaseModel):
    """ORM-backed cart line item response."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    cart_id: str
    dish_id: str
    quantity: int
    created_at: datetime
    updated_at: datetime


class CartResponse(BaseModel):
    """ORM-backed shopping cart response."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    restaurant_id: str | None
    status: CartStatus
    version: int
    items: list[CartItemResponse]
    created_at: datetime
    updated_at: datetime


class CartPreviewItemResponse(BaseModel):
    """Validated preview line item sourced from live Dish data."""

    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int


class CartPreviewResponse(BaseModel):
    """Validated order preview contract (no delivery fee, tax, or confirmation token yet).

    `cart_id` and `cart_version` are None when the user has no active cart row yet
    (preview is strictly read-only and never creates a cart).
    """

    cart_id: str | None
    cart_version: int | None
    restaurant_id: str | None
    items: list[CartPreviewItemResponse]
    subtotal: int
    total: int
    eta_minutes: int | None
    eta_basis: ETABasis | None
    default_budget: float | None = None
    exceeds_default_budget: bool = False
    requires_extra_confirmation: bool
    warnings: list[str]
    validation_errors: list[str]


# --- Phase 2B Checkpoint 3: Restaurant catalog & menu response schemas ---


class RestaurantETAInfo(BaseModel):
    """Estimated delivery time breakdown with explicit provenance (`eta_basis`)."""

    prep_minutes: int | None
    distance_km: float | None
    travel_minutes: int | None
    handoff_minutes: int | None
    eta_minutes: int | None
    eta_basis: ETABasis | None
    is_estimated_location: bool | None


class RestaurantSummaryResponse(BaseModel):
    """Public restaurant representation (excludes private user data; surfaces heuristic description-flag metadata).

    `avg_dish_price` is the arithmetic mean of `price` across ALL dishes belonging
    to this restaurant; it is separate from the dataset's `price_band` (1..4).

    `description_flagged` / `description_flag_reasons` surface ingestion-time heuristic
    prompt-injection warnings as defense-in-depth metadata only. ALL restaurant
    descriptions and dish names must still be treated as untrusted data even when unflagged.

    `compatible_dish_count` is the number of dishes in this restaurant that pass
    `evaluate_dish_safety()` for the authenticated user's current diet and declared
    allergens (failing closed on unknown allergen metadata). It is `None` for
    unauthenticated requests.
    """

    id: str
    name: str
    city: str
    cuisine: str
    description: str
    description_flagged: bool = False
    description_flag_reasons: list[str] = Field(default_factory=list)
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    within_open_hours: bool
    is_available_now: bool
    availability_reason: str
    price_band: int
    avg_dish_price: float | None
    dish_count: int
    compatible_dish_count: int | None = None
    has_veg_options: bool
    has_jain_options: bool
    eta: RestaurantETAInfo


class RestaurantListResponse(BaseModel):
    """Response envelope for GET /api/restaurants."""

    items: list[RestaurantSummaryResponse]
    total: int


class MenuDishResponse(BaseModel):
    """Menu dish representation with optional per-user compatibility annotations."""

    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    allergens_known: bool
    price: int
    prep_minutes: int
    rating: float
    diet_compatible: bool | None = None
    allergen_safe: bool | None = None
    is_compatible: bool | None = None
    safety_reasons: list[str] = Field(default_factory=list)
    safety_warnings: list[str] = Field(default_factory=list)


class MenuResponse(BaseModel):
    """Response envelope for GET /api/restaurants/{restaurant_id}/menu."""

    restaurant: RestaurantSummaryResponse
    items: list[MenuDishResponse]
    total: int
