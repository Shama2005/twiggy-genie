"""Thin MCP tool handlers delegating 100% of business logic to shared backend services.

Untrusted restaurant/menu descriptions are always returned verbatim as plain data and
must never be treated as instructions by an AI assistant.
"""

import json
import logging
import math
from collections.abc import Callable
from datetime import datetime
from typing import Any

from mcp.server.fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session

from mcp_server.auth import MCPAuthenticationError, SessionFactory, require_mcp_user_id
from mcp_server.config import ensure_backend_on_path

ensure_backend_on_path()

from app.core.config import get_settings  # noqa: E402
from app.db.models import User  # noqa: E402
from app.schemas.commerce import (  # noqa: E402
    CartItemCreateRequest,
    CartItemUpdateRequest,
    CartResponse,
)
from app.schemas.orders import (  # noqa: E402
    OrderCancelRequest,
    OrderPlaceRequest,
    OrderResponse,
)
from app.services.cart import (  # noqa: E402
    CartConflictError,
    CartResourceNotFoundError,
    CartValidationError,
    add_item_to_cart,
    preview_active_cart,
    update_cart_item_quantity,
)
from app.services.catalog import get_restaurant_menu, search_restaurants  # noqa: E402
from app.services.hours import now_ist  # noqa: E402
from app.services.orders import (  # noqa: E402
    OrderConflictError,
    OrderNotFoundError,
    cancel_order,
    create_order_preview,
    get_order,
    place_order,
)

_logger = logging.getLogger(__name__)

# Exact allowlist of permitted argument names per tool (enforced by MCPBearerAuthMiddleware).
TOOL_ALLOWED_ARGS: dict[str, frozenset[str]] = {
    "search_restaurants": frozenset(
        {
            "city",
            "cuisine",
            "veg_only",
            "jain_only",
            "max_price_band",
            "max_avg_price",
            "min_rating",
            "max_eta_minutes",
            "query",
            "include_closed",
        }
    ),
    "get_menu": frozenset(
        {
            "restaurant_id",
            "veg_type",
            "jain_only",
            "max_price",
            "max_spice",
            "min_rating",
            "exclude_allergens",
            "compatible_only",
        }
    ),
    "add_to_cart": frozenset({"dish_id", "quantity", "replace_quantity"}),
    "view_cart": frozenset(),
    "preview_order": frozenset(),
    "place_order": frozenset({"confirmation_id"}),
    "track_order": frozenset({"order_id"}),
    "cancel_order": frozenset({"order_id", "reason"}),
}

_SAFE_DOMAIN_ERRORS = (
    MCPAuthenticationError,
    CartResourceNotFoundError,
    CartConflictError,
    CartValidationError,
    OrderNotFoundError,
    OrderConflictError,
    ValueError,
)


def _resolve_domain_error_code(exc: Exception) -> str:
    if isinstance(exc, MCPAuthenticationError):
        return "MCP_AUTH_ERROR"
    if isinstance(exc, CartResourceNotFoundError):
        return "CART_RESOURCE_NOT_FOUND"
    if isinstance(exc, CartConflictError):
        return "CART_CONFLICT"
    if isinstance(exc, CartValidationError):
        return "CART_VALIDATION_ERROR"
    if isinstance(exc, (OrderNotFoundError, OrderConflictError)):
        raw_code = getattr(exc, "error_code", None)
        if isinstance(raw_code, str) and raw_code:
            return raw_code
        return "ORDER_NOT_FOUND" if isinstance(exc, OrderNotFoundError) else "ORDER_CONFLICT"
    if isinstance(exc, ValueError):
        return "INVALID_ARGUMENT"
    return "INTERNAL_ERROR"


def _load_authenticated_user(db: Session, user_id: str) -> User:
    user = db.get(User, user_id)
    if user is None or user.profile is None:
        raise MCPAuthenticationError("Authenticated user account not found.")
    return user


def _handle_tool_error(exc: Exception) -> ToolError:
    if isinstance(exc, _SAFE_DOMAIN_ERRORS):
        payload = {
            "error_code": _resolve_domain_error_code(exc),
            "message": str(exc),
        }
        return ToolError(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    _logger.error("Unhandled MCP tool error (%s)", type(exc).__name__)
    return ToolError("An internal error occurred while processing your request.")


class TwiggyMCPTools:
    """Binds a DB session factory and clock to the 8 Twiggy MCP tools."""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        clock: Callable[[], datetime] = now_ist,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock

    def search_restaurants(
        self,
        city: str | None = None,
        cuisine: str | None = None,
        veg_only: bool = False,
        jain_only: bool = False,
        max_price_band: int | None = None,
        max_avg_price: float | None = None,
        min_rating: float | None = None,
        max_eta_minutes: int | None = None,
        query: str | None = None,
        include_closed: bool = False,
    ) -> dict[str, Any]:
        db: Session | None = None
        try:
            user_id = require_mcp_user_id()
            if max_price_band is not None:
                if (
                    isinstance(max_price_band, bool)
                    or not isinstance(max_price_band, int)
                    or not (1 <= max_price_band <= 4)
                ):
                    raise ValueError("max_price_band must be an integer between 1 and 4.")
            if max_avg_price is not None:
                if (
                    isinstance(max_avg_price, bool)
                    or not isinstance(max_avg_price, (int, float))
                    or not math.isfinite(max_avg_price)
                    or max_avg_price <= 0
                ):
                    raise ValueError("max_avg_price must be a finite number greater than 0.")
            if min_rating is not None:
                if (
                    isinstance(min_rating, bool)
                    or not isinstance(min_rating, (int, float))
                    or not math.isfinite(min_rating)
                    or not (0.0 <= min_rating <= 5.0)
                ):
                    raise ValueError("min_rating must be a finite number between 0 and 5.")
            if max_eta_minutes is not None:
                if (
                    isinstance(max_eta_minutes, bool)
                    or not isinstance(max_eta_minutes, int)
                    or max_eta_minutes <= 0
                ):
                    raise ValueError("max_eta_minutes must be an integer greater than 0.")

            db = self._session_factory()
            user = _load_authenticated_user(db, user_id)
            results = search_restaurants(
                db,
                at_time=self._clock(),
                profile=user.profile,
                city=city,
                cuisine=cuisine,
                veg_only=veg_only,
                jain_only=jain_only,
                max_price_band=max_price_band,
                max_avg_price=max_avg_price,
                min_rating=min_rating,
                max_eta_minutes=max_eta_minutes,
                query=query,
                include_closed=include_closed,
            )
            return {
                "items": [r.model_dump(mode="json") for r in results],
                "total": len(results),
            }
        except Exception as exc:
            raise _handle_tool_error(exc) from None
        finally:
            if db is not None:
                db.close()

    def get_menu(
        self,
        restaurant_id: str,
        veg_type: str | None = None,
        jain_only: bool = False,
        max_price: int | None = None,
        max_spice: int | None = None,
        min_rating: float | None = None,
        exclude_allergens: list[str] | None = None,
        compatible_only: bool = False,
    ) -> dict[str, Any]:
        db: Session | None = None
        try:
            user_id = require_mcp_user_id()
            db = self._session_factory()
            user = _load_authenticated_user(db, user_id)
            if not restaurant_id or not restaurant_id.strip():
                raise ValueError("restaurant_id is required.")
            if veg_type is not None and veg_type not in ("veg", "egg", "nonveg"):
                raise ValueError("veg_type must be one of: veg, egg, nonveg.")
            if max_price is not None and max_price <= 0:
                raise ValueError("max_price must be positive.")
            if max_spice is not None and not (0 <= max_spice <= 5):
                raise ValueError("max_spice must be between 0 and 5.")
            if min_rating is not None and not (0.0 <= min_rating <= 5.0):
                raise ValueError("min_rating must be between 0 and 5.")

            menu = get_restaurant_menu(
                db,
                restaurant_id=restaurant_id,
                at_time=self._clock(),
                profile=user.profile,
                veg_type=veg_type,
                jain_only=jain_only,
                max_price=max_price,
                max_spice=max_spice,
                min_rating=min_rating,
                exclude_allergens=exclude_allergens,
                compatible_only=compatible_only,
            )
            if menu is None:
                raise OrderNotFoundError(f"Restaurant '{restaurant_id}' not found.")
            return menu.model_dump(mode="json")
        except Exception as exc:
            raise _handle_tool_error(exc) from None
        finally:
            if db is not None:
                db.close()

    def add_to_cart(
        self,
        dish_id: str,
        quantity: int = 1,
        replace_quantity: bool = False,
    ) -> dict[str, Any]:
        db: Session | None = None
        try:
            user_id = require_mcp_user_id()
            db = self._session_factory()
            _load_authenticated_user(db, user_id)
            if isinstance(quantity, bool):
                raise ValueError("quantity must be an integer between 1 and 50.")

            if replace_quantity:
                req = CartItemUpdateRequest(quantity=quantity)
                cart = update_cart_item_quantity(
                    db,
                    user_id=user_id,
                    dish_id=dish_id.strip(),
                    quantity=req.quantity,
                    at_time=self._clock(),
                )
            else:
                req_add = CartItemCreateRequest(dish_id=dish_id, quantity=quantity)
                cart = add_item_to_cart(
                    db,
                    user_id=user_id,
                    dish_id=req_add.dish_id,
                    quantity=req_add.quantity,
                    at_time=self._clock(),
                )
            return CartResponse.model_validate(cart).model_dump(mode="json")
        except Exception as exc:
            raise _handle_tool_error(exc) from None
        finally:
            if db is not None:
                db.close()

    def view_cart(self) -> dict[str, Any]:
        db: Session | None = None
        try:
            user_id = require_mcp_user_id()
            db = self._session_factory()
            user = _load_authenticated_user(db, user_id)
            settings = get_settings()
            preview = preview_active_cart(
                db,
                user_id=user_id,
                profile=user.profile,
                at_time=self._clock(),
                high_value_threshold_inr=settings.high_value_budget_threshold_inr,
            )
            return preview.model_dump(mode="json")
        except Exception as exc:
            raise _handle_tool_error(exc) from None
        finally:
            if db is not None:
                db.close()

    def preview_order(self) -> dict[str, Any]:
        db: Session | None = None
        try:
            user_id = require_mcp_user_id()
            db = self._session_factory()
            _load_authenticated_user(db, user_id)
            settings = get_settings()
            preview = create_order_preview(
                db,
                user_id=user_id,
                at_time=self._clock(),
                high_value_threshold_inr=settings.high_value_budget_threshold_inr,
                confirmation_ttl_seconds=settings.confirmation_ttl_seconds,
                frontend_origin=settings.resolved_frontend_origin(),
            )
            return preview.model_dump(mode="json")
        except Exception as exc:
            raise _handle_tool_error(exc) from None
        finally:
            if db is not None:
                db.close()

    def place_order(self, confirmation_id: str) -> dict[str, Any]:
        db: Session | None = None
        try:
            user_id = require_mcp_user_id()
            db = self._session_factory()
            _load_authenticated_user(db, user_id)
            settings = get_settings()
            req = OrderPlaceRequest(confirmation_id=confirmation_id)
            order = place_order(
                db,
                user_id=user_id,
                confirmation_id=req.confirmation_id,
                at_time=self._clock(),
                high_value_threshold_inr=settings.high_value_budget_threshold_inr,
            )
            return OrderResponse.model_validate(order).model_dump(mode="json")
        except Exception as exc:
            raise _handle_tool_error(exc) from None
        finally:
            if db is not None:
                db.close()

    def track_order(self, order_id: str) -> dict[str, Any]:
        db: Session | None = None
        try:
            user_id = require_mcp_user_id()
            db = self._session_factory()
            _load_authenticated_user(db, user_id)
            if not order_id or not order_id.strip():
                raise ValueError("order_id is required.")
            order = get_order(db, user_id=user_id, order_id=order_id)
            return OrderResponse.model_validate(order).model_dump(mode="json")
        except Exception as exc:
            raise _handle_tool_error(exc) from None
        finally:
            if db is not None:
                db.close()

    def cancel_order(self, order_id: str, reason: str | None = None) -> dict[str, Any]:
        db: Session | None = None
        try:
            user_id = require_mcp_user_id()
            db = self._session_factory()
            _load_authenticated_user(db, user_id)
            if not order_id or not order_id.strip():
                raise ValueError("order_id is required.")
            req = OrderCancelRequest(reason=reason)
            order = cancel_order(db, user_id=user_id, order_id=order_id, reason=req.reason)
            return OrderResponse.model_validate(order).model_dump(mode="json")
        except Exception as exc:
            raise _handle_tool_error(exc) from None
        finally:
            if db is not None:
                db.close()
