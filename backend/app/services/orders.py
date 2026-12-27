"""Order preview, atomic placement, tracking, cancellation, and deterministic simulator."""

import hmac
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, selectinload

from app.db.models import (
    Cart,
    Order,
    OrderConfirmation,
    OrderItem,
    OrderStatusEvent,
    Profile,
    User,
)
from app.db.tx import (
    MAX_TX_RETRIES,
    backoff,
    begin_write_transaction,
    dialect_name,
    is_retryable_db_error,
    utcnow,
)
from app.schemas.orders import CANCELLABLE_ORDER_STATUSES, OrderPreviewResponse
from app.services.confirmations import (
    build_approval_url,
    evaluate_live_order_state,
    generate_confirmation_token,
    generate_high_value_challenge,
    hash_secret,
    load_cart_with_menu,
)

NEXT_SIMULATOR_STATUS: dict[str, str] = {
    "PLACED": "ACCEPTED",
    "ACCEPTED": "PREPARING",
    "PREPARING": "OUT_FOR_DELIVERY",
    "OUT_FOR_DELIVERY": "DELIVERED",
}


class OrderServiceError(Exception):
    """Base error raised by order and approval services."""

    default_error_code: str = "ORDER_SERVICE_ERROR"

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        self.error_code: str = error_code or self.default_error_code


class OrderNotFoundError(OrderServiceError):
    """Raised when an order or confirmation does not exist (or belongs to another user)."""

    default_error_code = "ORDER_NOT_FOUND"


class OrderConflictError(OrderServiceError):
    """Raised when business rules, expiry, approval, fingerprint, or races block an action."""

    default_error_code = "ORDER_CONFLICT"


def _sort_order_relations(order: Order) -> Order:
    order.items.sort(key=lambda item: item.dish_id)
    order.status_events.sort(key=lambda ev: (ev.created_at, ev.id))
    return order


def _reload_order(db: Session, order_id: str, user_id: str) -> Order:
    """Expire cached ORM state after SQL updates and reload the order with sorted relations."""
    db.expire_all()
    stmt = (
        select(Order)
        .options(selectinload(Order.items), selectinload(Order.status_events))
        .where(Order.id == order_id, Order.user_id == user_id)
    )
    order = db.scalars(stmt).first()
    if order is None:
        raise OrderNotFoundError("Order not found.", error_code="ORDER_NOT_FOUND")
    return _sort_order_relations(order)


def create_order_preview(
    db: Session,
    *,
    user_id: str,
    at_time: datetime,
    high_value_threshold_inr: int,
    confirmation_ttl_seconds: int,
    frontend_origin: str,
) -> OrderPreviewResponse:
    """Validate the active cart and mint an OrderConfirmation only when valid."""
    for attempt in range(MAX_TX_RETRIES):
        try:
            begin_write_transaction(db)
            now_utc = utcnow()

            user = db.get(User, user_id)
            profile = db.get(Profile, user_id)
            if user is None or profile is None:
                raise OrderNotFoundError("User account not found.", error_code="USER_NOT_FOUND")

            active_cart = db.scalars(
                select(Cart).where(Cart.user_id == user_id, Cart.status == "ACTIVE")
            ).first()
            loaded_cart = load_cart_with_menu(db, active_cart.id) if active_cart is not None else None

            evaluation = evaluate_live_order_state(
                cart=loaded_cart,
                user=user,
                profile=profile,
                at_time=at_time,
                high_value_threshold_inr=high_value_threshold_inr,
            )

            if evaluation.validation_errors or evaluation.cart_id is None or evaluation.fingerprint is None:
                db.rollback()
                return OrderPreviewResponse(
                    cart_id=evaluation.cart_id,
                    cart_version=evaluation.cart_version,
                    restaurant_id=evaluation.restaurant_id,
                    items=evaluation.items,
                    subtotal=evaluation.subtotal,
                    total=evaluation.total,
                    delivery_address=evaluation.delivery_address,
                    delivery_city=evaluation.delivery_city,
                    eta_minutes=evaluation.eta_minutes,
                    eta_basis=evaluation.eta_basis,  # type: ignore[arg-type]
                    default_budget=evaluation.default_budget,
                    exceeds_default_budget=evaluation.exceeds_default_budget,
                    requires_extra_confirmation=evaluation.requires_extra_confirmation,
                    confirmation_id=None,
                    confirmation_ref=None,
                    expires_at=None,
                    approval_url=None,
                    warnings=evaluation.warnings,
                    validation_errors=evaluation.validation_errors,
                )

            raw_token = generate_confirmation_token()
            token_hash = hash_secret(raw_token)
            raw_challenge: str | None = None
            challenge_hash: str | None = None
            if evaluation.requires_extra_confirmation:
                raw_challenge = generate_high_value_challenge()
                challenge_hash = hash_secret(raw_challenge)

            expires_at = now_utc + timedelta(seconds=confirmation_ttl_seconds)
            preview_snapshot: dict[str, object] = {
                "restaurant_id": evaluation.restaurant_id,
                "items": [item.model_dump() for item in evaluation.items],
                "subtotal": evaluation.subtotal,
                "total": evaluation.total,
                "delivery_address": evaluation.delivery_address,
                "delivery_city": evaluation.delivery_city,
                "eta_minutes": evaluation.eta_minutes,
                "eta_basis": evaluation.eta_basis,
                "warnings": list(evaluation.warnings),
            }

            confirmation = OrderConfirmation(
                user_id=user_id,
                cart_id=evaluation.cart_id,
                cart_version=evaluation.cart_version or 1,
                token_hash=token_hash,
                cart_fingerprint=evaluation.fingerprint,
                total_snapshot=evaluation.total,
                requires_extra_confirmation=evaluation.requires_extra_confirmation,
                preview_snapshot=preview_snapshot,
                expires_at=expires_at,
                high_value_challenge_hash=challenge_hash,
                created_at=now_utc,
            )
            db.add(confirmation)
            db.flush()
            confirmation_ref = confirmation.id
            db.commit()

            approval_url = (
                build_approval_url(frontend_origin, confirmation_ref, raw_challenge)
                if raw_challenge is not None
                else None
            )

            return OrderPreviewResponse(
                cart_id=evaluation.cart_id,
                cart_version=evaluation.cart_version,
                restaurant_id=evaluation.restaurant_id,
                items=evaluation.items,
                subtotal=evaluation.subtotal,
                total=evaluation.total,
                delivery_address=evaluation.delivery_address,
                delivery_city=evaluation.delivery_city,
                eta_minutes=evaluation.eta_minutes,
                eta_basis=evaluation.eta_basis,  # type: ignore[arg-type]
                default_budget=evaluation.default_budget,
                exceeds_default_budget=evaluation.exceeds_default_budget,
                requires_extra_confirmation=evaluation.requires_extra_confirmation,
                confirmation_id=raw_token,
                confirmation_ref=confirmation_ref,
                expires_at=expires_at,
                approval_url=approval_url,
                warnings=evaluation.warnings,
                validation_errors=[],
            )
        except (OrderNotFoundError, OrderConflictError):
            if db.in_transaction():
                db.rollback()
            raise
        except IntegrityError as exc:
            db.rollback()
            raise OrderConflictError(
                "Could not create confirmation; please try again.",
                error_code="ORDER_CONFLICT_CONCURRENT",
            ) from exc
        except OperationalError as exc:
            db.rollback()
            if not is_retryable_db_error(db, exc) or attempt == MAX_TX_RETRIES - 1:
                raise
            backoff(attempt)
        except Exception:
            db.rollback()
            raise

    raise OrderConflictError(
        "Could not create order preview due to concurrent updates.",
        error_code="ORDER_CONFLICT_CONCURRENT",
    )


def place_order(
    db: Session,
    *,
    user_id: str,
    confirmation_id: str,
    at_time: datetime,
    high_value_threshold_inr: int,
) -> Order:
    """Atomically validate confirmation + live state, create order snapshots, and close cart."""
    token_hash = hash_secret(confirmation_id.strip())

    for attempt in range(MAX_TX_RETRIES):
        try:
            begin_write_transaction(db)
            now_utc = utcnow()

            conf_stmt = select(OrderConfirmation).where(
                OrderConfirmation.token_hash == token_hash,
                OrderConfirmation.user_id == user_id,
            )
            if dialect_name(db) == "postgresql":
                conf_stmt = conf_stmt.with_for_update()
            conf = db.scalars(conf_stmt).first()
            if conf is None:
                raise OrderNotFoundError(
                    "Order confirmation not found.",
                    error_code="CONFIRMATION_NOT_FOUND",
                )

            if conf.consumed_at is not None or conf.order_id is not None:
                raise OrderConflictError(
                    "Order confirmation has already been used.",
                    error_code="CONFIRMATION_ALREADY_USED",
                )
            if conf.expires_at <= now_utc:
                raise OrderConflictError(
                    "Order confirmation has expired; please preview again.",
                    error_code="CONFIRMATION_EXPIRED",
                )
            if conf.requires_extra_confirmation and conf.high_value_approved_at is None:
                raise OrderConflictError(
                    f"Orders above ₹{high_value_threshold_inr} require explicit browser approval before placement.",
                    error_code="HIGH_VALUE_APPROVAL_REQUIRED",
                )

            cart_stmt = select(Cart).where(Cart.id == conf.cart_id, Cart.user_id == user_id)
            if dialect_name(db) == "postgresql":
                cart_stmt = cart_stmt.with_for_update()
            cart = db.scalars(cart_stmt).first()
            if cart is None or cart.status != "ACTIVE" or cart.version != conf.cart_version:
                raise OrderConflictError(
                    "Cart changed after preview; please preview again.",
                    error_code="CART_CHANGED",
                )

            fresh_user = db.get(User, user_id)
            fresh_profile = db.get(Profile, user_id)
            if fresh_user is None or fresh_profile is None:
                raise OrderNotFoundError("User account not found.", error_code="USER_NOT_FOUND")

            loaded_cart = load_cart_with_menu(db, cart.id)
            evaluation = evaluate_live_order_state(
                cart=loaded_cart,
                user=fresh_user,
                profile=fresh_profile,
                at_time=at_time,
                high_value_threshold_inr=high_value_threshold_inr,
            )
            if evaluation.validation_errors:
                raise OrderConflictError(
                    " ".join(evaluation.validation_errors),
                    error_code="ORDER_VALIDATION_FAILED",
                )
            if (
                evaluation.restaurant_id is None
                or evaluation.fingerprint is None
                or evaluation.total != conf.total_snapshot
                or not hmac.compare_digest(evaluation.fingerprint, conf.cart_fingerprint)
            ):
                raise OrderConflictError(
                    "Order details changed after preview; please preview again.",
                    error_code="ORDER_DETAILS_CHANGED",
                )

            order = Order(
                user_id=user_id,
                restaurant_id=evaluation.restaurant_id,
                source_cart_id=cart.id,
                status="PLACED",
                subtotal=evaluation.subtotal,
                total=evaluation.total,
                eta_minutes=evaluation.eta_minutes,
                eta_basis=evaluation.eta_basis,
                delivery_address_snapshot=evaluation.delivery_address,
                delivery_city_snapshot=evaluation.delivery_city,
                created_at=now_utc,
                updated_at=now_utc,
            )
            db.add(order)
            db.flush()
            order_id = order.id

            for item in evaluation.items:
                db.add(
                    OrderItem(
                        order_id=order_id,
                        dish_id=item.dish_id,
                        dish_name_snapshot=item.name,
                        unit_price_snapshot=item.unit_price,
                        quantity=item.quantity,
                        line_total=item.line_total,
                        created_at=now_utc,
                    )
                )

            db.add(
                OrderStatusEvent(
                    order_id=order_id,
                    previous_status=None,
                    new_status="PLACED",
                    actor="user",
                    note="Order placed",
                    created_at=now_utc,
                )
            )
            db.flush()

            # Atomic paired update satisfies ck_order_confirmations_consumed_order_pair at all times.
            conf_update = db.execute(
                update(OrderConfirmation)
                .where(
                    OrderConfirmation.id == conf.id,
                    OrderConfirmation.user_id == user_id,
                    OrderConfirmation.consumed_at.is_(None),
                    OrderConfirmation.order_id.is_(None),
                    OrderConfirmation.expires_at > now_utc,
                    (
                        OrderConfirmation.requires_extra_confirmation.is_(False)
                        | OrderConfirmation.high_value_approved_at.is_not(None)
                    ),
                )
                .values(consumed_at=now_utc, order_id=order_id)
            )
            if conf_update.rowcount != 1:
                raise OrderConflictError(
                    "Order confirmation has already been used or expired.",
                    error_code="CONFIRMATION_ALREADY_USED",
                )

            cart_update = db.execute(
                update(Cart)
                .where(
                    Cart.id == cart.id,
                    Cart.user_id == user_id,
                    Cart.status == "ACTIVE",
                    Cart.version == conf.cart_version,
                )
                .values(status="ORDERED", version=Cart.version + 1, updated_at=now_utc)
            )
            if cart_update.rowcount != 1:
                raise OrderConflictError(
                    "Cart changed after preview; please preview again.",
                    error_code="CART_CHANGED",
                )

            db.commit()
            return _reload_order(db, order_id, user_id)
        except (OrderNotFoundError, OrderConflictError):
            if db.in_transaction():
                db.rollback()
            raise
        except IntegrityError as exc:
            db.rollback()
            raise OrderConflictError(
                "Order could not be placed because this cart or confirmation was already used.",
                error_code="CONFIRMATION_ALREADY_USED",
            ) from exc
        except OperationalError as exc:
            db.rollback()
            if not is_retryable_db_error(db, exc) or attempt == MAX_TX_RETRIES - 1:
                raise
            backoff(attempt)
        except Exception:
            db.rollback()
            raise

    raise OrderConflictError(
        "Could not place order due to concurrent updates; please retry.",
        error_code="ORDER_CONFLICT_CONCURRENT",
    )


def list_orders(db: Session, *, user_id: str) -> list[Order]:
    """Return all orders owned by `user_id`, newest first."""
    stmt = (
        select(Order)
        .options(selectinload(Order.items), selectinload(Order.status_events))
        .where(Order.user_id == user_id)
        .order_by(Order.created_at.desc(), Order.id.desc())
    )
    orders = list(db.scalars(stmt).all())
    return [_sort_order_relations(order) for order in orders]


def get_order(db: Session, *, user_id: str, order_id: str) -> Order:
    """Return a single order scoped to `user_id`, or raise OrderNotFoundError."""
    stmt = (
        select(Order)
        .options(selectinload(Order.items), selectinload(Order.status_events))
        .where(Order.id == order_id.strip(), Order.user_id == user_id)
    )
    order = db.scalars(stmt).first()
    if order is None:
        raise OrderNotFoundError("Order not found.", error_code="ORDER_NOT_FOUND")
    return _sort_order_relations(order)


def cancel_order(
    db: Session,
    *,
    user_id: str,
    order_id: str,
    reason: str | None = None,
) -> Order:
    """Atomically cancel an order if currently PLACED or ACCEPTED (actor='user')."""
    cleaned_reason = reason.strip() if reason and reason.strip() else None

    for attempt in range(MAX_TX_RETRIES):
        try:
            begin_write_transaction(db)
            now_utc = utcnow()

            stmt = select(Order).where(Order.id == order_id.strip(), Order.user_id == user_id)
            if dialect_name(db) == "postgresql":
                stmt = stmt.with_for_update()
            order = db.scalars(stmt).first()
            if order is None:
                raise OrderNotFoundError("Order not found.", error_code="ORDER_NOT_FOUND")

            previous_status = order.status
            if previous_status not in CANCELLABLE_ORDER_STATUSES:
                raise OrderConflictError(
                    f"Order cannot be cancelled in status '{previous_status}'.",
                    error_code="ORDER_NOT_CANCELLABLE",
                )

            oid = order.id
            res = db.execute(
                update(Order)
                .where(
                    Order.id == oid,
                    Order.user_id == user_id,
                    Order.status.in_(tuple(CANCELLABLE_ORDER_STATUSES)),
                )
                .values(
                    status="CANCELLED",
                    cancelled_at=now_utc,
                    cancellation_reason=cleaned_reason,
                    updated_at=now_utc,
                )
            )
            if res.rowcount != 1:
                raise OrderConflictError(
                    "Order status changed concurrently; cancellation blocked.",
                    error_code="ORDER_CONFLICT_CONCURRENT",
                )

            db.add(
                OrderStatusEvent(
                    order_id=oid,
                    previous_status=previous_status,
                    new_status="CANCELLED",
                    actor="user",
                    note=cleaned_reason or "Cancelled by user",
                    created_at=now_utc,
                )
            )
            db.commit()
            return _reload_order(db, oid, user_id)
        except (OrderNotFoundError, OrderConflictError):
            if db.in_transaction():
                db.rollback()
            raise
        except IntegrityError as exc:
            db.rollback()
            raise OrderConflictError(
                "Order status changed concurrently; cancellation blocked.",
                error_code="ORDER_CONFLICT_CONCURRENT",
            ) from exc
        except OperationalError as exc:
            db.rollback()
            if not is_retryable_db_error(db, exc) or attempt == MAX_TX_RETRIES - 1:
                raise
            backoff(attempt)
        except Exception:
            db.rollback()
            raise

    raise OrderConflictError(
        "Could not cancel order due to concurrent updates; please retry.",
        error_code="ORDER_CONFLICT_CONCURRENT",
    )


def advance_order_status(
    db: Session,
    *,
    user_id: str,
    order_id: str,
) -> Order:
    """Deterministically advance an order exactly one step forward (actor='simulator')."""
    for attempt in range(MAX_TX_RETRIES):
        try:
            begin_write_transaction(db)
            now_utc = utcnow()

            stmt = select(Order).where(Order.id == order_id.strip(), Order.user_id == user_id)
            if dialect_name(db) == "postgresql":
                stmt = stmt.with_for_update()
            order = db.scalars(stmt).first()
            if order is None:
                raise OrderNotFoundError("Order not found.")

            previous_status = order.status
            next_status = NEXT_SIMULATOR_STATUS.get(previous_status)
            if next_status is None:
                raise OrderConflictError(
                    f"Order cannot be advanced from terminal status '{previous_status}'.",
                    error_code="ORDER_VALIDATION_FAILED",
                )

            oid = order.id
            res = db.execute(
                update(Order)
                .where(
                    Order.id == oid,
                    Order.user_id == user_id,
                    Order.status == previous_status,
                )
                .values(status=next_status, updated_at=now_utc)
            )
            if res.rowcount != 1:
                raise OrderConflictError(
                    "Order status changed concurrently; advance blocked.",
                    error_code="ORDER_CONFLICT_CONCURRENT",
                )

            db.add(
                OrderStatusEvent(
                    order_id=oid,
                    previous_status=previous_status,
                    new_status=next_status,
                    actor="simulator",
                    note=f"Order status advanced to {next_status}",
                    created_at=now_utc,
                )
            )
            db.commit()
            return _reload_order(db, oid, user_id)
        except (OrderNotFoundError, OrderConflictError):
            if db.in_transaction():
                db.rollback()
            raise
        except IntegrityError as exc:
            db.rollback()
            raise OrderConflictError(
                "Order status changed concurrently; advance blocked.",
                error_code="ORDER_CONFLICT_CONCURRENT",
            ) from exc
        except OperationalError as exc:
            db.rollback()
            if not is_retryable_db_error(db, exc) or attempt == MAX_TX_RETRIES - 1:
                raise
            backoff(attempt)
        except Exception:
            db.rollback()
            raise

    raise OrderConflictError(
        "Could not advance order due to concurrent updates; please retry.",
        error_code="ORDER_CONFLICT_CONCURRENT",
    )
