"""Confirmation token/challenge hashing, canonical fingerprinting, and live order validation."""

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session, selectinload

from app.db.models import Cart, CartItem, Dish, Profile, Restaurant, User
from app.schemas.orders import OrderPreviewItemResponse
from app.services.catalog import resolve_restaurant_eta
from app.services.eta import max_prep_minutes
from app.services.hours import check_restaurant_availability
from app.services.safety import evaluate_dish_safety


def generate_confirmation_token() -> str:
    """Generate a high-entropy single-use placement confirmation token (`cnf_...`)."""
    return f"cnf_{secrets.token_urlsafe(32)}"


def generate_high_value_challenge() -> str:
    """Generate a high-entropy human-approval challenge secret (`hvc_...`)."""
    return f"hvc_{secrets.token_urlsafe(32)}"


def hash_secret(raw_value: str) -> str:
    """Return the SHA-256 hex digest of a high-entropy token or challenge."""
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()


def verify_secret_hash(raw_value: str, expected_hash: str) -> bool:
    """Constant-time verification of a raw token/challenge against its SHA-256 digest."""
    if not raw_value or not expected_hash:
        return False
    return hmac.compare_digest(hash_secret(raw_value), expected_hash)


def build_approval_url(frontend_origin: str, confirmation_ref: str, raw_challenge: str) -> str:
    """Build browser approval URL keeping the challenge in `#fragment` (never sent to server)."""
    return f"{frontend_origin.rstrip('/')}/approve-order/{confirmation_ref}#challenge={raw_challenge}"


def resolve_effective_delivery_address(user: User, profile: Profile) -> tuple[str, str, str | None]:
    """Resolve effective delivery address/city snapshot.

    Rules:
    - Non-empty delivery address is used verbatim.
    - Eval users with a blank delivery address may fall back to their non-empty city.
    - Non-eval users with a blank delivery address are blocked.
    """
    city = (profile.city or "").strip()
    raw_address = (profile.delivery_address or "").strip()
    if raw_address:
        return raw_address, city, None
    if user.is_eval_user and city:
        return city, city, None
    return "", city, "Delivery address is required before placing an order."


def build_cart_fingerprint(
    *,
    restaurant_id: str,
    items: list[OrderPreviewItemResponse],
    subtotal: int,
    total: int,
    delivery_address: str,
    delivery_city: str,
    eta_minutes: int | None,
    eta_basis: str | None,
) -> str:
    """Compute SHA-256 digest over canonical JSON of every material preview field."""
    payload: dict[str, object] = {
        "restaurant_id": restaurant_id,
        "items": [
            {
                "dish_id": item.dish_id,
                "name": item.name,
                "quantity": int(item.quantity),
                "unit_price": int(item.unit_price),
                "line_total": int(item.line_total),
            }
            for item in sorted(items, key=lambda i: i.dish_id)
        ],
        "subtotal": int(subtotal),
        "total": int(total),
        "delivery_address": delivery_address,
        "delivery_city": delivery_city,
        "eta_minutes": int(eta_minutes) if eta_minutes is not None else None,
        "eta_basis": eta_basis,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class LiveOrderEvaluation:
    """Result of validating an active cart against live DB state, safety rules, and ETA."""

    cart_id: str | None
    cart_version: int | None
    restaurant_id: str | None
    items: list[OrderPreviewItemResponse]
    subtotal: int
    total: int
    delivery_address: str
    delivery_city: str
    eta_minutes: int | None
    eta_basis: str | None
    default_budget: float | None
    exceeds_default_budget: bool
    requires_extra_confirmation: bool
    warnings: list[str]
    validation_errors: list[str]
    fingerprint: str | None


def load_cart_with_menu(db: Session, cart_id: str) -> Cart | None:
    """Eager-load cart items, dishes, and restaurants cleanly."""
    from sqlalchemy import select

    stmt = (
        select(Cart)
        .options(
            selectinload(Cart.items)
            .selectinload(CartItem.dish)
            .selectinload(Dish.restaurant)
        )
        .where(Cart.id == cart_id)
    )
    return db.scalars(stmt).first()


def evaluate_live_order_state(
    *,
    cart: Cart | None,
    user: User,
    profile: Profile,
    at_time: datetime,
    high_value_threshold_inr: int,
) -> LiveOrderEvaluation:
    """Revalidate all live ordering rules without mutating the DB or minting tokens."""
    effective_address, delivery_city, address_error = resolve_effective_delivery_address(user, profile)
    default_budget = float(profile.default_budget) if profile.default_budget is not None else None

    if cart is None or not cart.items:
        return LiveOrderEvaluation(
            cart_id=cart.id if cart is not None else None,
            cart_version=cart.version if cart is not None else None,
            restaurant_id=cart.restaurant_id if cart is not None else None,
            items=[],
            subtotal=0,
            total=0,
            delivery_address=effective_address,
            delivery_city=delivery_city,
            eta_minutes=None,
            eta_basis=None,
            default_budget=default_budget,
            exceeds_default_budget=False,
            requires_extra_confirmation=False,
            warnings=[],
            validation_errors=["Cart is empty."],
            fingerprint=None,
        )

    validation_errors: list[str] = []
    warnings: list[str] = []
    preview_items: list[OrderPreviewItemResponse] = []

    if address_error is not None:
        validation_errors.append(address_error)

    ordered_items = sorted(cart.items, key=lambda i: i.dish_id)
    restaurant_ids = {item.dish.restaurant_id for item in ordered_items}
    if len(restaurant_ids) > 1 or (
        cart.restaurant_id is not None and any(rid != cart.restaurant_id for rid in restaurant_ids)
    ):
        validation_errors.append("Cart contains dishes from multiple restaurants.")

    primary_restaurant: Restaurant = ordered_items[0].dish.restaurant
    availability = check_restaurant_availability(
        is_open=primary_restaurant.is_open,
        open_hours=primary_restaurant.open_hours,
        at_time=at_time,
    )
    if not availability.is_available_now:
        validation_errors.append(
            f"Restaurant '{primary_restaurant.name}' is currently unavailable ({availability.reason})."
        )

    subtotal = 0
    prep_times: list[int] = []
    for item in ordered_items:
        dish = item.dish
        line_total = int(dish.price) * int(item.quantity)
        subtotal += line_total
        prep_times.append(int(dish.prep_minutes))

        preview_items.append(
            OrderPreviewItemResponse(
                dish_id=dish.id,
                name=dish.name,
                quantity=int(item.quantity),
                unit_price=int(dish.price),
                line_total=line_total,
            )
        )

        safety = evaluate_dish_safety(
            diet=profile.diet,
            user_allergens=profile.allergens,
            veg_type=dish.veg_type,
            jain_friendly=dish.jain_friendly,
            dish_allergens=dish.allergens,
            allergens_known=dish.allergens_known,
        )
        if not safety.is_safe:
            for reason in safety.reasons:
                validation_errors.append(f"{dish.name} ({dish.id}): {reason}")
        for warning in safety.warnings:
            warnings.append(f"{dish.name} ({dish.id}): {warning}")

    # Agreed decision: delivery fee is ₹0, so total equals subtotal.
    total = subtotal
    eta_info = resolve_restaurant_eta(
        restaurant=primary_restaurant,
        prep_minutes=max_prep_minutes(prep_times),
        profile=profile,
    )

    requires_extra_confirmation = total > high_value_threshold_inr
    exceeds_default_budget = default_budget is not None and total > default_budget
    if requires_extra_confirmation:
        warnings.append(
            f"Order total (₹{total}) exceeds ₹{high_value_threshold_inr}; explicit browser approval is required."
        )
    if exceeds_default_budget and default_budget is not None:
        warnings.append(
            f"Order total (₹{total}) exceeds your default budget (₹{default_budget:g})."
        )

    fingerprint: str | None = None
    if not validation_errors:
        fingerprint = build_cart_fingerprint(
            restaurant_id=primary_restaurant.id,
            items=preview_items,
            subtotal=subtotal,
            total=total,
            delivery_address=effective_address,
            delivery_city=delivery_city,
            eta_minutes=eta_info.eta_minutes,
            eta_basis=eta_info.eta_basis,
        )

    return LiveOrderEvaluation(
        cart_id=cart.id,
        cart_version=cart.version,
        restaurant_id=primary_restaurant.id,
        items=preview_items,
        subtotal=subtotal,
        total=total,
        delivery_address=effective_address,
        delivery_city=delivery_city,
        eta_minutes=eta_info.eta_minutes,
        eta_basis=eta_info.eta_basis,
        default_budget=default_budget,
        exceeds_default_budget=exceeds_default_budget,
        requires_extra_confirmation=requires_extra_confirmation,
        warnings=warnings,
        validation_errors=validation_errors,
        fingerprint=fingerprint,
    )
