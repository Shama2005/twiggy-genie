"""ORM models for Phase 1 (restaurants, dishes), Phase 2A (users, profiles), Phase 2B (carts), and Phase 3 (orders)."""

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    text,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class UTCDateTime(TypeDecorator[datetime]):
    """Store UTC timestamps portably and always return timezone-aware UTC datetimes.

    SQLite strips timezone offsets from DateTime(timezone=True), returning naive
    datetimes on read; this decorator normalizes bound values to UTC and re-attaches
    timezone.utc on read so API serialization stays consistent with PostgreSQL.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("UTCDateTime requires a timezone-aware datetime.")
        return value.astimezone(timezone.utc)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _default_confirmation_expiry() -> datetime:
    return _utcnow() + timedelta(seconds=300)


def _new_uuid() -> str:
    return str(uuid.uuid4())


class Restaurant(Base):
    """Restaurant seeded verbatim from the official Twiggy Genie v1 dataset."""

    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("rating >= 0 AND rating <= 5", name="ck_restaurants_rating_range"),
        CheckConstraint("price_band >= 1 AND price_band <= 4", name="ck_restaurants_price_band_range"),
        CheckConstraint("lat >= -90 AND lat <= 90", name="ck_restaurants_lat_range"),
        CheckConstraint("lng >= -180 AND lng <= 180", name="ck_restaurants_lng_range"),
    )

    # Preserves official IDs (R001..R120) expected by automated evaluation tests.
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    city: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    cuisine: Mapped[str] = mapped_column(String(64), nullable=False, index=True)

    # Untrusted dataset text: stored unmodified for audit/evals, never treated as instructions.
    description: Mapped[str] = mapped_column(Text, nullable=False)
    description_flagged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    description_flag_reasons: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)
    rating: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    open_hours: Mapped[str] = mapped_column(String(32), nullable=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, index=True)
    price_band: Mapped[int] = mapped_column(Integer, nullable=False, index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )

    dishes: Mapped[list["Dish"]] = relationship(
        back_populates="restaurant",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class Dish(Base):
    """Menu dish seeded verbatim from the official Twiggy Genie v1 dataset."""

    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint("veg_type IN ('veg', 'egg', 'nonveg')", name="ck_dishes_veg_type"),
        # Real v1 dataset contains spice_level=0 (e.g., mild South Indian items/desserts) through 5.
        CheckConstraint("spice_level >= 0 AND spice_level <= 5", name="ck_dishes_spice_level_range"),
        CheckConstraint("price > 0", name="ck_dishes_price_positive"),
        CheckConstraint("prep_minutes > 0", name="ck_dishes_prep_minutes_positive"),
        CheckConstraint("rating >= 0 AND rating <= 5", name="ck_dishes_rating_range"),
    )

    # Preserves official IDs (D0001..D3000) expected by automated evaluation tests.
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("restaurants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    veg_type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    jain_friendly: Mapped[bool] = mapped_column(Boolean, nullable=False, index=True)
    spice_level: Mapped[int] = mapped_column(Integer, nullable=False)

    # Explicit list of allergens. `allergens_known=False` marks uncertain/missing info for M5 safety.
    allergens: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    allergens_known: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    price: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    prep_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    rating: Mapped[float] = mapped_column(Float, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )

    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes")


class User(Base):
    """Authenticated user account (regular or freshly created evaluation user)."""

    __tablename__ = "users"

    # Stored as UUID4 string for identical portability across SQLite and PostgreSQL.
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    email: Mapped[str] = mapped_column(String(254), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_eval_user: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )

    profile: Mapped["Profile"] = relationship(
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    carts: Mapped[list["Cart"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="select",
    )
    orders: Mapped[list["Order"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="select",
    )
    order_confirmations: Mapped[list["OrderConfirmation"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="select",
    )


class Profile(Base):
    """Per-user delivery preferences and dietary safety constraints (1:1 with User)."""

    __tablename__ = "profiles"
    __table_args__ = (
        CheckConstraint(
            "diet IN ('veg', 'jain', 'eggetarian', 'nonveg')",
            name="ck_profiles_diet",
        ),
        CheckConstraint("default_budget > 0", name="ck_profiles_default_budget_positive"),
        CheckConstraint("lat IS NULL OR (lat >= -90 AND lat <= 90)", name="ck_profiles_lat_range"),
        CheckConstraint("lng IS NULL OR (lng >= -180 AND lng <= 180)", name="ck_profiles_lng_range"),
    )

    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    city: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    delivery_address: Mapped[str] = mapped_column(Text, nullable=False, default="")
    lat: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)

    diet: Mapped[str] = mapped_column(String(16), nullable=False, default="veg")
    allergens: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    default_budget: Mapped[float] = mapped_column(Float, nullable=False, default=500.0)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )

    user: Mapped[User] = relationship(back_populates="profile")


class Cart(Base):
    """User-owned shopping cart (at most one ACTIVE cart per user enforced by DB index)."""

    __tablename__ = "carts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ACTIVE', 'ORDERED', 'CLEARED')",
            name="ck_carts_status",
        ),
        CheckConstraint("version >= 1", name="ck_carts_version_positive"),
        Index("ix_carts_user_status", "user_id", "status"),
        # Portable partial unique index: enforces one ACTIVE cart per user on both SQLite & PostgreSQL
        # while still permitting unlimited ORDERED / CLEARED historical carts.
        Index(
            "uq_carts_one_active_per_user",
            "user_id",
            unique=True,
            sqlite_where=text("status = 'ACTIVE'"),
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Nullable when an active cart is empty. RESTRICT prevents deleting a restaurant referenced by a cart.
    restaurant_id: Mapped[str | None] = mapped_column(
        String(16),
        ForeignKey("restaurants.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )

    user: Mapped[User] = relationship(back_populates="carts")
    restaurant: Mapped[Restaurant | None] = relationship()
    items: Mapped[list["CartItem"]] = relationship(
        back_populates="cart",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class CartItem(Base):
    """Line item inside a Cart. Price is never stored here; live Dish.price is authoritative."""

    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_cart_dish"),
        CheckConstraint("quantity >= 1 AND quantity <= 50", name="ck_cart_items_quantity_range"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    cart_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("carts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # RESTRICT prevents deleting a dish while referenced by any cart item.
    dish_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("dishes.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )

    cart: Mapped[Cart] = relationship(back_populates="items")
    dish: Mapped[Dish] = relationship()


class Order(Base):
    """Immutable snapshot of a placed food order and its lifecycle state."""

    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')",
            name="ck_orders_status",
        ),
        CheckConstraint("subtotal > 0", name="ck_orders_subtotal_positive"),
        CheckConstraint("total > 0", name="ck_orders_total_positive"),
        CheckConstraint("total = subtotal", name="ck_orders_total_matches_subtotal"),
        CheckConstraint(
            "eta_minutes IS NULL OR eta_minutes >= 0",
            name="ck_orders_eta_minutes_non_negative",
        ),
        UniqueConstraint("source_cart_id", name="uq_orders_source_cart_id"),
        Index("ix_orders_user_created", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    restaurant_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("restaurants.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    # Links back to the cart that produced this order (unique constraint provides the lookup index).
    source_cart_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("carts.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PLACED", index=True)
    subtotal: Mapped[int] = mapped_column(Integer, nullable=False)
    total: Mapped[int] = mapped_column(Integer, nullable=False)
    eta_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    eta_basis: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    delivery_address_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    delivery_city_snapshot: Mapped[str] = mapped_column(String(64), nullable=False)
    cancelled_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, default=None)
    cancellation_reason: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
    )

    user: Mapped[User] = relationship(back_populates="orders")
    restaurant: Mapped[Restaurant] = relationship()
    source_cart: Mapped[Cart | None] = relationship()
    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    status_events: Mapped[list["OrderStatusEvent"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    confirmation: Mapped["OrderConfirmation | None"] = relationship(
        back_populates="order",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class OrderItem(Base):
    """Frozen line-item snapshot preserved even if the restaurant later edits its menu."""

    __tablename__ = "order_items"
    __table_args__ = (
        UniqueConstraint("order_id", "dish_id", name="uq_order_items_order_dish"),
        CheckConstraint("unit_price_snapshot > 0", name="ck_order_items_unit_price_positive"),
        CheckConstraint("quantity >= 1 AND quantity <= 50", name="ck_order_items_quantity_range"),
        CheckConstraint(
            "line_total = unit_price_snapshot * quantity",
            name="ck_order_items_line_total_matches",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    order_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dish_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("dishes.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    dish_name_snapshot: Mapped[str] = mapped_column(String(200), nullable=False)
    unit_price_snapshot: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    line_total: Mapped[int] = mapped_column(Integer, nullable=False)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_utcnow)

    order: Mapped[Order] = relationship(back_populates="items")
    dish: Mapped[Dish] = relationship()


class OrderConfirmation(Base):
    """Single-use, time-limited approval record binding user consent to an exact preview."""

    __tablename__ = "order_confirmations"
    __table_args__ = (
        CheckConstraint("cart_version >= 1", name="ck_order_confirmations_cart_version_positive"),
        CheckConstraint("total_snapshot > 0", name="ck_order_confirmations_total_positive"),
        CheckConstraint(
            "(consumed_at IS NULL AND order_id IS NULL) OR "
            "(consumed_at IS NOT NULL AND order_id IS NOT NULL)",
            name="ck_order_confirmations_consumed_order_pair",
        ),
        CheckConstraint(
            "(requires_extra_confirmation = FALSE AND high_value_challenge_hash IS NULL "
            "AND high_value_approved_at IS NULL) OR "
            "(requires_extra_confirmation = TRUE AND high_value_challenge_hash IS NOT NULL)",
            name="ck_order_confirmations_high_value_approval",
        ),
        UniqueConstraint("token_hash", name="uq_order_confirmations_token_hash"),
        UniqueConstraint("order_id", name="uq_order_confirmations_order_id"),
        UniqueConstraint(
            "high_value_challenge_hash",
            name="uq_order_confirmations_high_value_challenge_hash",
        ),
        Index("ix_order_confirmations_user_expires", "user_id", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    cart_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("carts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    cart_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # Unique constraint `uq_order_confirmations_token_hash` provides the lookup index.
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    cart_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    total_snapshot: Mapped[int] = mapped_column(Integer, nullable=False)
    requires_extra_confirmation: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    preview_snapshot: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=_default_confirmation_expiry,
        index=True,
    )
    consumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, default=None)
    # ON DELETE CASCADE keeps ck_order_confirmations_consumed_order_pair satisfied if an Order is deleted.
    # Unique constraint `uq_order_confirmations_order_id` provides the lookup index.
    order_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=True,
    )
    # Unique constraint `uq_order_confirmations_high_value_challenge_hash` provides the lookup index.
    high_value_challenge_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        default=None,
    )
    high_value_approved_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime,
        nullable=True,
        default=None,
    )

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_utcnow)

    user: Mapped[User] = relationship(back_populates="order_confirmations")
    cart: Mapped[Cart] = relationship()
    order: Mapped[Order | None] = relationship(back_populates="confirmation")


class OrderStatusEvent(Base):
    """Append-only history row enforcing valid order lifecycle transitions at the DB layer."""

    __tablename__ = "order_status_events"
    __table_args__ = (
        CheckConstraint(
            "previous_status IS NULL OR previous_status IN "
            "('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')",
            name="ck_order_status_events_previous_status",
        ),
        CheckConstraint(
            "new_status IN "
            "('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')",
            name="ck_order_status_events_new_status",
        ),
        CheckConstraint(
            "actor IN ('system', 'user', 'simulator')",
            name="ck_order_status_events_actor",
        ),
        # Explicit `IS NOT NULL` avoids SQL three-valued logic (NULL OR FALSE = NULL passes CHECK!).
        CheckConstraint(
            "(previous_status IS NULL AND new_status = 'PLACED') "
            "OR (previous_status IS NOT NULL AND ("
            "  (previous_status = 'PLACED' AND new_status IN ('ACCEPTED', 'CANCELLED')) "
            "  OR (previous_status = 'ACCEPTED' AND new_status IN ('PREPARING', 'CANCELLED')) "
            "  OR (previous_status = 'PREPARING' AND new_status = 'OUT_FOR_DELIVERY') "
            "  OR (previous_status = 'OUT_FOR_DELIVERY' AND new_status = 'DELIVERED')"
            "))",
            name="ck_order_status_events_valid_transition",
        ),
        UniqueConstraint(
            "order_id",
            "previous_status",
            "new_status",
            name="uq_order_status_events_order_transition",
        ),
        # SQL treats NULL != NULL in unique constraints, so enforce one initial event explicitly.
        Index(
            "uq_order_status_events_single_initial",
            "order_id",
            unique=True,
            sqlite_where=text("previous_status IS NULL"),
            postgresql_where=text("previous_status IS NULL"),
        ),
        Index("ix_order_status_events_order_created", "order_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    order_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    previous_status: Mapped[str | None] = mapped_column(String(24), nullable=True, default=None)
    new_status: Mapped[str] = mapped_column(String(24), nullable=False)
    actor: Mapped[str] = mapped_column(String(32), nullable=False, default="system")
    note: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_utcnow, index=True)

    order: Mapped[Order] = relationship(back_populates="status_events")
