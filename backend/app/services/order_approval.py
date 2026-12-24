"""Interactive browser-only high-value order approval service."""

import hmac
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.db.models import Cart, OrderConfirmation, Profile, User
from app.db.tx import (
    MAX_TX_RETRIES,
    backoff,
    begin_write_transaction,
    dialect_name,
    is_retryable_db_error,
    utcnow,
)
from app.schemas.orders import (
    OrderConfirmationViewResponse,
    OrderHighValueApprovalResponse,
    OrderPreviewItemResponse,
)
from app.services.confirmations import (
    evaluate_live_order_state,
    load_cart_with_menu,
    verify_secret_hash,
)
from app.services.orders import OrderConflictError, OrderNotFoundError


def _load_user_confirmation(
    db: Session,
    *,
    confirmation_ref: str,
    user_id: str,
    for_update: bool = False,
) -> OrderConfirmation | None:
    stmt = select(OrderConfirmation).where(
        OrderConfirmation.id == confirmation_ref.strip(),
        OrderConfirmation.user_id == user_id,
    )
    if for_update and dialect_name(db) == "postgresql":
        stmt = stmt.with_for_update()
    return db.scalars(stmt).first()


def get_confirmation_view(
    db: Session,
    *,
    user_id: str,
    confirmation_ref: str,
    now: datetime | None = None,
) -> OrderConfirmationViewResponse:
    """Return the server-authoritative summary for the browser approval page (no hashes)."""
    now_utc = now or utcnow()
    conf = _load_user_confirmation(db, confirmation_ref=confirmation_ref, user_id=user_id)
    if conf is None:
        raise OrderNotFoundError("Order confirmation not found.")

    if conf.consumed_at is not None or conf.order_id is not None:
        raise OrderConflictError("Order confirmation has already been used.")
    if conf.expires_at <= now_utc:
        raise OrderConflictError("Order confirmation has expired; please preview again.")

    snap = conf.preview_snapshot
    raw_items = snap.get("items", [])
    items = [OrderPreviewItemResponse.model_validate(item) for item in raw_items]  # type: ignore[arg-type]
    raw_warnings = snap.get("warnings", [])
    warnings = [str(w) for w in raw_warnings] if isinstance(raw_warnings, list) else []

    return OrderConfirmationViewResponse(
        confirmation_ref=conf.id,
        cart_id=conf.cart_id,
        cart_version=conf.cart_version,
        restaurant_id=str(snap["restaurant_id"]),
        items=items,
        subtotal=int(snap["subtotal"]),  # type: ignore[arg-type]
        total=int(snap["total"]),  # type: ignore[arg-type]
        delivery_address=str(snap["delivery_address"]),
        delivery_city=str(snap["delivery_city"]),
        eta_minutes=int(snap["eta_minutes"]) if snap.get("eta_minutes") is not None else None,  # type: ignore[arg-type]
        eta_basis=str(snap["eta_basis"]) if snap.get("eta_basis") is not None else None,
        requires_extra_confirmation=conf.requires_extra_confirmation,
        high_value_approved_at=conf.high_value_approved_at,
        expires_at=conf.expires_at,
        warnings=warnings,
    )


def approve_high_value_confirmation(
    db: Session,
    *,
    user_id: str,
    confirmation_ref: str,
    challenge: str,
    at_time: datetime,
    high_value_threshold_inr: int,
) -> OrderHighValueApprovalResponse:
    """Atomically record interactive browser approval for a high-value confirmation."""
    for attempt in range(MAX_TX_RETRIES):
        try:
            begin_write_transaction(db)
            now_utc = utcnow()

            conf = _load_user_confirmation(
                db,
                confirmation_ref=confirmation_ref,
                user_id=user_id,
                for_update=True,
            )
            if conf is None:
                raise OrderNotFoundError("Order confirmation not found.")

            if not conf.requires_extra_confirmation or not conf.high_value_challenge_hash:
                raise OrderConflictError("This confirmation does not require high-value approval.")

            # Wrong challenge returns 404 so callers cannot probe confirmation state.
            if not verify_secret_hash(challenge, conf.high_value_challenge_hash):
                raise OrderNotFoundError("Order confirmation not found.")

            if conf.consumed_at is not None or conf.order_id is not None:
                raise OrderConflictError("Order confirmation has already been used.")
            if conf.expires_at <= now_utc:
                raise OrderConflictError("Order confirmation has expired; please preview again.")
            if conf.high_value_approved_at is not None:
                raise OrderConflictError("High-value approval has already been completed.")

            cart_stmt = select(Cart).where(Cart.id == conf.cart_id, Cart.user_id == user_id)
            if dialect_name(db) == "postgresql":
                cart_stmt = cart_stmt.with_for_update()
            cart = db.scalars(cart_stmt).first()
            if cart is None or cart.status != "ACTIVE" or cart.version != conf.cart_version:
                raise OrderConflictError("Cart changed after preview; please preview again.")

            fresh_user = db.get(User, user_id)
            fresh_profile = db.get(Profile, user_id)
            if fresh_user is None or fresh_profile is None:
                raise OrderNotFoundError("User account not found.")

            loaded_cart = load_cart_with_menu(db, cart.id)
            evaluation = evaluate_live_order_state(
                cart=loaded_cart,
                user=fresh_user,
                profile=fresh_profile,
                at_time=at_time,
                high_value_threshold_inr=high_value_threshold_inr,
            )
            if evaluation.validation_errors:
                raise OrderConflictError(" ".join(evaluation.validation_errors))
            if (
                evaluation.fingerprint is None
                or evaluation.total != conf.total_snapshot
                or not hmac.compare_digest(evaluation.fingerprint, conf.cart_fingerprint)
            ):
                raise OrderConflictError("Order details changed after preview; please preview again.")

            conf_id = conf.id
            expires_at = conf.expires_at
            res = db.execute(
                update(OrderConfirmation)
                .where(
                    OrderConfirmation.id == conf_id,
                    OrderConfirmation.user_id == user_id,
                    OrderConfirmation.requires_extra_confirmation.is_(True),
                    OrderConfirmation.high_value_approved_at.is_(None),
                    OrderConfirmation.consumed_at.is_(None),
                    OrderConfirmation.order_id.is_(None),
                    OrderConfirmation.expires_at > now_utc,
                )
                .values(high_value_approved_at=now_utc)
            )
            if res.rowcount != 1:
                raise OrderConflictError("High-value approval could not be completed; please preview again.")

            db.commit()
            return OrderHighValueApprovalResponse(
                confirmation_ref=conf_id,
                high_value_approved_at=now_utc,
                expires_at=expires_at,
            )
        except (OrderNotFoundError, OrderConflictError):
            if db.in_transaction():
                db.rollback()
            raise
        except IntegrityError as exc:
            db.rollback()
            raise OrderConflictError("High-value approval conflicted with a concurrent update.") from exc
        except OperationalError as exc:
            db.rollback()
            if not is_retryable_db_error(db, exc) or attempt == MAX_TX_RETRIES - 1:
                raise
            backoff(attempt)
        except Exception:
            db.rollback()
            raise

    raise OrderConflictError("Could not complete high-value approval due to concurrent updates.")
