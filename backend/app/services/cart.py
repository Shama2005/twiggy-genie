"""Concurrency-safe cart management and read-only order preview service.

Three-layer concurrency design:
1. Write lock before reading:
   - SQLite: explicit `BEGIN IMMEDIATE` before any SELECT inside mutation transactions.
   - PostgreSQL: `SELECT ... FOR UPDATE` on the user's active cart row.
2. Atomic conditional SQL updates (no blind read-modify-write):
   - Single-restaurant claim + atomic `version = version + 1`.
   - Atomic `quantity = quantity + :added` with `<= 50` bound.
   - Atomic `version = version + 1` on every real mutation.
3. Bounded retry + guaranteed rollback:
   - Retries `IntegrityError` (unique constraint races) and transient SQLite
     `OperationalError` (`database is locked` / `database is busy`).
   - Always calls `db.rollback()` on failure so the caller's Session stays usable.
"""

import random
import time
from datetime import datetime, timezone

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, selectinload

from app.db.models import Cart, CartItem, Dish, Profile, Restaurant
from app.schemas.commerce import (
    MAX_CART_ITEM_QUANTITY,
    CartPreviewItemResponse,
    CartPreviewResponse,
)
from app.services.catalog import resolve_restaurant_eta
from app.services.eta import max_prep_minutes
from app.services.hours import check_restaurant_availability
from app.services.safety import evaluate_dish_safety

_MAX_TX_RETRIES = 5


class CartServiceError(Exception):
    """Base error raised by cart service operations."""


class CartResourceNotFoundError(CartServiceError):
    """Raised when a requested dish or cart item does not exist."""


class CartConflictError(CartServiceError):
    """Raised when a business/safety/availability/single-restaurant rule blocks the action."""


class CartValidationError(CartServiceError):
    """Raised when a resulting cart state violates validation rules (e.g., qty > 50)."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dialect_name(db: Session) -> str:
    return db.get_bind().dialect.name


def _is_transient_sqlite_lock(exc: OperationalError) -> bool:
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def _begin_write_transaction(db: Session) -> None:
    """Ensure a fresh write-locked transaction on SQLite before any SELECT runs."""
    if _dialect_name(db) == "sqlite":
        if db.in_transaction():
            db.rollback()
        db.execute(text("BEGIN IMMEDIATE"))


def _backoff(attempt: int) -> None:
    time.sleep(0.015 * (attempt + 1) + random.uniform(0.0, 0.015))


def _load_active_cart(db: Session, user_id: str, *, for_update: bool = False) -> Cart | None:
    stmt = select(Cart).where(Cart.user_id == user_id, Cart.status == "ACTIVE")
    if for_update and _dialect_name(db) == "postgresql":
        stmt = stmt.with_for_update()
    return db.scalars(stmt).first()


def _reload_cart_with_items(db: Session, cart_id: str) -> Cart:
    """Expire cached ORM state after raw SQL UPDATE/DELETE and reload cleanly."""
    db.expire_all()
    stmt = select(Cart).options(selectinload(Cart.items)).where(Cart.id == cart_id)
    cart = db.scalars(stmt).first()
    if cart is None:
        raise CartResourceNotFoundError("Active cart could not be reloaded.")
    # Sort items deterministically by dish_id for stable API responses.
    cart.items.sort(key=lambda item: item.dish_id)
    return cart


def _atomic_bump_version(db: Session, cart_id: str, now: datetime) -> None:
    res = db.execute(
        update(Cart)
        .where(Cart.id == cart_id)
        .values(version=Cart.version + 1, updated_at=now)
    )
    if res.rowcount != 1:
        raise CartConflictError("Active cart was modified or removed concurrently; please retry.")


def _atomic_claim_restaurant_and_bump_version(
    db: Session,
    cart_id: str,
    restaurant_id: str,
    now: datetime,
) -> bool:
    """Atomically bind an empty cart to `restaurant_id` (or confirm match) and bump version."""
    res = db.execute(
        update(Cart)
        .where(
            Cart.id == cart_id,
            (Cart.restaurant_id.is_(None)) | (Cart.restaurant_id == restaurant_id),
        )
        .values(restaurant_id=restaurant_id, version=Cart.version + 1, updated_at=now)
    )
    return res.rowcount == 1


def _load_dish_with_restaurant(db: Session, dish_id: str) -> Dish:
    stmt = (
        select(Dish)
        .options(selectinload(Dish.restaurant))
        .where(Dish.id == dish_id.strip())
    )
    dish = db.scalars(stmt).first()
    if dish is None:
        raise CartResourceNotFoundError(f"Dish '{dish_id}' not found.")
    return dish


def _validate_dish_orderable(
    dish: Dish,
    profile: Profile,
    at_time: datetime,
) -> None:
    """Enforce restaurant availability/open hours and user dietary/allergen safety."""
    restaurant: Restaurant = dish.restaurant
    availability = check_restaurant_availability(
        is_open=restaurant.is_open,
        open_hours=restaurant.open_hours,
        at_time=at_time,
    )
    if not availability.is_available_now:
        raise CartConflictError(
            f"Restaurant '{restaurant.name}' is currently unavailable ({availability.reason})."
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
        raise CartConflictError(" ".join(safety.reasons))


def get_or_create_active_cart(db: Session, *, user_id: str) -> Cart:
    """Return the user's ACTIVE cart, creating an empty one if none exists."""
    for attempt in range(_MAX_TX_RETRIES):
        try:
            _begin_write_transaction(db)
            existing = _load_active_cart(db, user_id, for_update=True)
            if existing is not None:
                cart_id = existing.id
                db.commit()
                return _reload_cart_with_items(db, cart_id)

            new_cart = Cart(user_id=user_id, restaurant_id=None, status="ACTIVE", version=1)
            db.add(new_cart)
            db.commit()
            return _reload_cart_with_items(db, new_cart.id)
        except IntegrityError:
            db.rollback()
            if attempt == _MAX_TX_RETRIES - 1:
                raise CartConflictError("Could not create active cart due to concurrent updates.")
            _backoff(attempt)
        except OperationalError as exc:
            db.rollback()
            if not _is_transient_sqlite_lock(exc) or attempt == _MAX_TX_RETRIES - 1:
                raise
            _backoff(attempt)
        except Exception:
            db.rollback()
            raise

    raise CartConflictError("Could not retrieve active cart due to concurrent updates.")


def add_item_to_cart(
    db: Session,
    *,
    user_id: str,
    dish_id: str,
    quantity: int,
    at_time: datetime,
) -> Cart:
    """Validate and atomically add a dish (or increment existing quantity) in one transaction.

    Never commits an empty cart separately when adding the first item.
    """
    for attempt in range(_MAX_TX_RETRIES):
        try:
            _begin_write_transaction(db)
            now = _utcnow()

            profile = db.get(Profile, user_id)
            if profile is None:
                raise CartConflictError("User profile is required to add items to cart.")

            dish = _load_dish_with_restaurant(db, dish_id)
            _validate_dish_orderable(dish, profile, at_time)

            cart = _load_active_cart(db, user_id, for_update=True)
            if cart is None:
                # Single transaction: create Cart (version=1) + first CartItem together.
                new_cart = Cart(
                    user_id=user_id,
                    restaurant_id=dish.restaurant_id,
                    status="ACTIVE",
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
                db.add(new_cart)
                db.flush()
                db.add(
                    CartItem(
                        cart_id=new_cart.id,
                        dish_id=dish.id,
                        quantity=quantity,
                        created_at=now,
                        updated_at=now,
                    )
                )
                cart_id = new_cart.id
                db.commit()
                return _reload_cart_with_items(db, cart_id)

            cart_id = cart.id
            claimed = _atomic_claim_restaurant_and_bump_version(
                db,
                cart_id=cart_id,
                restaurant_id=dish.restaurant_id,
                now=now,
            )
            if not claimed:
                db.rollback()
                raise CartConflictError(
                    "Your cart already contains items from another restaurant. "
                    "Clear your cart before adding dishes from a different restaurant."
                )

            # Atomic increment prevents lost updates under concurrent duplicate additions.
            inc = db.execute(
                update(CartItem)
                .where(
                    CartItem.cart_id == cart_id,
                    CartItem.dish_id == dish.id,
                    CartItem.quantity + quantity <= MAX_CART_ITEM_QUANTITY,
                )
                .values(quantity=CartItem.quantity + quantity, updated_at=now)
            )
            if inc.rowcount == 0:
                existing_item = db.scalars(
                    select(CartItem).where(
                        CartItem.cart_id == cart_id,
                        CartItem.dish_id == dish.id,
                    )
                ).first()
                if existing_item is not None:
                    db.rollback()
                    raise CartValidationError(
                        f"Total quantity for '{dish.name}' cannot exceed {MAX_CART_ITEM_QUANTITY} "
                        f"(current: {existing_item.quantity}, requested add: {quantity})."
                    )
                db.add(
                    CartItem(
                        cart_id=cart_id,
                        dish_id=dish.id,
                        quantity=quantity,
                        created_at=now,
                        updated_at=now,
                    )
                )

            db.commit()
            return _reload_cart_with_items(db, cart_id)
        except (CartResourceNotFoundError, CartConflictError, CartValidationError):
            if db.in_transaction():
                db.rollback()
            raise
        except IntegrityError:
            db.rollback()
            if attempt == _MAX_TX_RETRIES - 1:
                raise CartConflictError("Could not update cart due to concurrent writes; please retry.")
            _backoff(attempt)
        except OperationalError as exc:
            db.rollback()
            if not _is_transient_sqlite_lock(exc) or attempt == _MAX_TX_RETRIES - 1:
                raise
            _backoff(attempt)
        except Exception:
            db.rollback()
            raise

    raise CartConflictError("Could not add item due to concurrent updates; please retry.")


def update_cart_item_quantity(
    db: Session,
    *,
    user_id: str,
    dish_id: str,
    quantity: int,
    at_time: datetime,
) -> Cart:
    """Update quantity of an existing cart item.

    - Same quantity: no-op (version unchanged).
    - Reduction: always allowed (even if restaurant closed or profile changed).
    - Increase: revalidates restaurant availability and dietary/allergen safety.
    """
    for attempt in range(_MAX_TX_RETRIES):
        try:
            _begin_write_transaction(db)
            now = _utcnow()

            cart = _load_active_cart(db, user_id, for_update=True)
            if cart is None:
                raise CartResourceNotFoundError(f"Dish '{dish_id}' is not in your cart.")

            item = db.scalars(
                select(CartItem).where(
                    CartItem.cart_id == cart.id,
                    CartItem.dish_id == dish_id.strip(),
                )
            ).first()
            if item is None:
                raise CartResourceNotFoundError(f"Dish '{dish_id}' is not in your cart.")

            if quantity == item.quantity:
                cart_id = cart.id
                db.commit()
                return _reload_cart_with_items(db, cart_id)

            if quantity > item.quantity:
                profile = db.get(Profile, user_id)
                if profile is None:
                    raise CartConflictError("User profile is required to increase item quantity.")
                dish = _load_dish_with_restaurant(db, item.dish_id)
                _validate_dish_orderable(dish, profile, at_time)

            res = db.execute(
                update(CartItem)
                .where(CartItem.id == item.id)
                .values(quantity=quantity, updated_at=now)
            )
            if res.rowcount != 1:
                raise CartResourceNotFoundError(f"Dish '{dish_id}' is no longer in your cart.")

            _atomic_bump_version(db, cart.id, now)
            cart_id = cart.id
            db.commit()
            return _reload_cart_with_items(db, cart_id)
        except (CartResourceNotFoundError, CartConflictError, CartValidationError):
            if db.in_transaction():
                db.rollback()
            raise
        except OperationalError as exc:
            db.rollback()
            if not _is_transient_sqlite_lock(exc) or attempt == _MAX_TX_RETRIES - 1:
                raise
            _backoff(attempt)
        except Exception:
            db.rollback()
            raise

    raise CartConflictError("Could not update item due to concurrent writes; please retry.")


def remove_cart_item(db: Session, *, user_id: str, dish_id: str) -> Cart:
    """Remove a specific dish from the user's cart (always allowed, even if closed/unsafe)."""
    for attempt in range(_MAX_TX_RETRIES):
        try:
            _begin_write_transaction(db)
            now = _utcnow()

            cart = _load_active_cart(db, user_id, for_update=True)
            if cart is None:
                raise CartResourceNotFoundError(f"Dish '{dish_id}' is not in your cart.")

            deleted = db.execute(
                delete(CartItem).where(
                    CartItem.cart_id == cart.id,
                    CartItem.dish_id == dish_id.strip(),
                )
            )
            if deleted.rowcount == 0:
                raise CartResourceNotFoundError(f"Dish '{dish_id}' is not in your cart.")

            remaining = db.scalar(
                select(func.count(CartItem.id)).where(CartItem.cart_id == cart.id)
            ) or 0
            if remaining == 0:
                db.execute(
                    update(Cart)
                    .where(Cart.id == cart.id)
                    .values(restaurant_id=None, version=Cart.version + 1, updated_at=now)
                )
            else:
                _atomic_bump_version(db, cart.id, now)

            cart_id = cart.id
            db.commit()
            return _reload_cart_with_items(db, cart_id)
        except CartResourceNotFoundError:
            if db.in_transaction():
                db.rollback()
            raise
        except OperationalError as exc:
            db.rollback()
            if not _is_transient_sqlite_lock(exc) or attempt == _MAX_TX_RETRIES - 1:
                raise
            _backoff(attempt)
        except Exception:
            db.rollback()
            raise

    raise CartConflictError("Could not remove item due to concurrent writes; please retry.")


def clear_active_cart(db: Session, *, user_id: str) -> Cart:
    """Clear all items from the user's active cart (no-op if already empty)."""
    for attempt in range(_MAX_TX_RETRIES):
        try:
            _begin_write_transaction(db)
            now = _utcnow()

            cart = _load_active_cart(db, user_id, for_update=True)
            if cart is None:
                raise CartResourceNotFoundError("No active cart found.")

            deleted = db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
            if deleted.rowcount > 0 or cart.restaurant_id is not None:
                db.execute(
                    update(Cart)
                    .where(Cart.id == cart.id)
                    .values(restaurant_id=None, version=Cart.version + 1, updated_at=now)
                )

            cart_id = cart.id
            db.commit()
            return _reload_cart_with_items(db, cart_id)
        except CartResourceNotFoundError:
            if db.in_transaction():
                db.rollback()
            raise
        except IntegrityError:
            db.rollback()
            if attempt == _MAX_TX_RETRIES - 1:
                raise CartConflictError("Could not clear cart due to concurrent writes; please retry.")
            _backoff(attempt)
        except OperationalError as exc:
            db.rollback()
            if not _is_transient_sqlite_lock(exc) or attempt == _MAX_TX_RETRIES - 1:
                raise
            _backoff(attempt)
        except Exception:
            db.rollback()
            raise

    raise CartConflictError("Could not clear cart due to concurrent writes; please retry.")


def preview_active_cart(
    db: Session,
    *,
    user_id: str,
    profile: Profile,
    at_time: datetime,
    high_value_threshold_inr: int,
) -> CartPreviewResponse:
    """Strictly read-only cart preview: never creates a cart, mutates state, or bumps version."""
    stmt = (
        select(Cart)
        .options(
            selectinload(Cart.items)
            .selectinload(CartItem.dish)
            .selectinload(Dish.restaurant)
        )
        .where(Cart.user_id == user_id, Cart.status == "ACTIVE")
    )
    cart = db.scalars(stmt).first()

    default_budget = float(profile.default_budget) if profile.default_budget is not None else None

    if cart is None or not cart.items:
        return CartPreviewResponse(
            cart_id=cart.id if cart is not None else None,
            cart_version=cart.version if cart is not None else None,
            restaurant_id=cart.restaurant_id if cart is not None else None,
            items=[],
            subtotal=0,
            total=0,
            eta_minutes=None,
            eta_basis=None,
            default_budget=default_budget,
            exceeds_default_budget=False,
            requires_extra_confirmation=False,
            warnings=[],
            validation_errors=["Cart is empty."],
        )

    validation_errors: list[str] = []
    warnings: list[str] = []
    preview_items: list[CartPreviewItemResponse] = []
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
        # Always compute from live Dish.price (never cached or client-supplied).
        line_total = dish.price * item.quantity
        subtotal += line_total
        prep_times.append(dish.prep_minutes)

        preview_items.append(
            CartPreviewItemResponse(
                dish_id=dish.id,
                name=dish.name,
                quantity=item.quantity,
                unit_price=dish.price,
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
            f"Order total (₹{total}) exceeds ₹{high_value_threshold_inr}; additional confirmation is required."
        )
    if exceeds_default_budget and default_budget is not None:
        warnings.append(
            f"Order total (₹{total}) exceeds your default budget (₹{default_budget:g})."
        )

    return CartPreviewResponse(
        cart_id=cart.id,
        cart_version=cart.version,
        restaurant_id=cart.restaurant_id,
        items=preview_items,
        subtotal=subtotal,
        total=total,
        eta_minutes=eta_info.eta_minutes,
        eta_basis=eta_info.eta_basis,
        default_budget=default_budget,
        exceeds_default_budget=exceeds_default_budget,
        requires_extra_confirmation=requires_extra_confirmation,
        warnings=warnings,
        validation_errors=validation_errors,
    )
