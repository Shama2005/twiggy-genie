"""Phase 3 Checkpoint 1 tests: Order ORM models, DB constraints, cascades, and schemas."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.base import Base
from app.db.models import (
    Cart,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    OrderStatusEvent,
    Profile,
    Restaurant,
    User,
)
from app.db.session import build_engine
from app.schemas.orders import (
    ALLOWED_ORDER_TRANSITIONS,
    CANCELLABLE_ORDER_STATUSES,
    OrderCancelRequest,
    OrderConfirmationViewResponse,
    OrderHighValueApprovalResponse,
    OrderHighValueApproveRequest,
    OrderItemResponse,
    OrderListResponse,
    OrderPlaceRequest,
    OrderPreviewItemResponse,
    OrderPreviewResponse,
    OrderResponse,
    OrderStatusEventResponse,
)

NOW_UTC = datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc)
HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64
HASH_D = "d" * 64


@pytest.fixture()
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    db_file = tmp_path / "test_orders_models.db"
    engine = build_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(
        bind=engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_basics(session: Session) -> tuple[User, Restaurant, Dish, Dish, Cart]:
    user = User(
        email="buyer@orders.test",
        password_hash="hashed",
        profile=Profile(
            name="Buyer",
            city="Bengaluru",
            delivery_address="12 MG Road, Bengaluru",
            diet="veg",
            allergens=[],
        ),
    )
    rest = Restaurant(
        id="R001",
        name="Dosa Corner",
        city="Bengaluru",
        cuisine="South Indian",
        description="Fresh South Indian.",
        lat=12.97,
        lng=77.59,
        rating=4.6,
        open_hours="08:00-23:00",
        is_open=True,
        price_band=2,
    )
    dish1 = Dish(
        id="D0001",
        restaurant_id="R001",
        name="Masala Dosa",
        veg_type="veg",
        jain_friendly=False,
        spice_level=2,
        allergens=[],
        allergens_known=True,
        price=150,
        prep_minutes=15,
        rating=4.5,
    )
    dish2 = Dish(
        id="D0002",
        restaurant_id="R001",
        name="Filter Coffee",
        veg_type="veg",
        jain_friendly=True,
        spice_level=0,
        allergens=["dairy"],
        allergens_known=True,
        price=60,
        prep_minutes=5,
        rating=4.7,
    )
    session.add_all([user, rest, dish1, dish2])
    session.flush()
    cart = Cart(user_id=user.id, restaurant_id=rest.id, status="ACTIVE", version=2)
    session.add(cart)
    session.commit()
    return user, rest, dish1, dish2, cart


def _make_order(
    user: User,
    rest: Restaurant,
    cart: Cart | None = None,
    *,
    status: str = "PLACED",
    subtotal: int = 360,
    total: int = 360,
    eta_minutes: int | None = 25,
    eta_basis: str | None = "city_centroid_fallback",
) -> Order:
    return Order(
        user_id=user.id,
        restaurant_id=rest.id,
        source_cart_id=cart.id if cart is not None else None,
        status=status,
        subtotal=subtotal,
        total=total,
        eta_minutes=eta_minutes,
        eta_basis=eta_basis,
        delivery_address_snapshot=user.profile.delivery_address,
        delivery_city_snapshot=user.profile.city,
    )


# --- Metadata, FK enforcement & valid record creation ---


def test_order_tables_indexes_and_sqlite_fk_enforcement(db_session: Session) -> None:
    fk_enabled = db_session.execute(text("PRAGMA foreign_keys")).scalar_one()
    assert fk_enabled == 1

    insp = inspect(db_session.get_bind())
    tables = set(insp.get_table_names())
    assert {"orders", "order_items", "order_confirmations", "order_status_events"}.issubset(tables)

    event_indexes = {idx["name"]: idx for idx in insp.get_indexes("order_status_events")}
    assert "uq_order_status_events_single_initial" in event_indexes
    assert event_indexes["uq_order_status_events_single_initial"]["unique"] in (1, True)

    single_init_obj = next(
        idx for idx in OrderStatusEvent.__table__.indexes if idx.name == "uq_order_status_events_single_initial"
    )
    assert single_init_obj.dialect_options["sqlite"]["where"] is not None
    assert single_init_obj.dialect_options["postgresql"]["where"] is not None


def test_valid_order_graph_uuids_utc_timestamps_and_snapshots(tmp_path: Path) -> None:
    db_file = tmp_path / "test_order_tz.db"
    engine = build_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

    try:
        with SessionFactory() as write_s:
            user, rest, dish1, dish2, cart = _seed_basics(write_s)
            order = _make_order(user, rest, cart, subtotal=360, total=360)
            write_s.add(order)
            write_s.flush()

            item1 = OrderItem(
                order_id=order.id,
                dish_id=dish1.id,
                dish_name_snapshot=dish1.name,
                unit_price_snapshot=dish1.price,
                quantity=2,
                line_total=300,
            )
            item2 = OrderItem(
                order_id=order.id,
                dish_id=dish2.id,
                dish_name_snapshot=dish2.name,
                unit_price_snapshot=dish2.price,
                quantity=1,
                line_total=60,
            )
            init_event = OrderStatusEvent(
                order_id=order.id,
                previous_status=None,
                new_status="PLACED",
                actor="user",
                note="Order placed",
            )
            conf = OrderConfirmation(
                user_id=user.id,
                cart_id=cart.id,
                cart_version=cart.version,
                token_hash=HASH_A,
                cart_fingerprint=HASH_B,
                total_snapshot=360,
                requires_extra_confirmation=False,
                preview_snapshot={"total": 360},
                consumed_at=NOW_UTC,
                order_id=order.id,
            )
            write_s.add_all([item1, item2, init_event, conf])
            write_s.commit()

            # Mutate live menu and profile after order creation; snapshots must stay frozen.
            dish1.name = "Renamed Dosa"
            dish1.price = 999
            user.profile.delivery_address = "99 New Street"
            write_s.commit()
            order_id = order.id
            conf_id = conf.id

        with SessionFactory() as read_s:
            loaded_order = read_s.get(Order, order_id)
            loaded_conf = read_s.get(OrderConfirmation, conf_id)
            assert loaded_order is not None and loaded_conf is not None

            assert len(loaded_order.id) == 36
            assert loaded_order.delivery_address_snapshot == "12 MG Road, Bengaluru"
            assert {i.dish_id: (i.dish_name_snapshot, i.unit_price_snapshot, i.line_total) for i in loaded_order.items} == {
                "D0001": ("Masala Dosa", 150, 300),
                "D0002": ("Filter Coffee", 60, 60),
            }
            assert len(loaded_order.status_events) == 1
            assert loaded_order.status_events[0].previous_status is None
            assert loaded_order.status_events[0].new_status == "PLACED"
            assert loaded_order.confirmation is not None
            assert loaded_order.confirmation.id == conf_id

            # Default confirmation expiry is ~300 seconds in UTC.
            ttl_diff = (loaded_conf.expires_at - loaded_conf.created_at).total_seconds()
            assert 299 <= ttl_diff <= 301

            for ts in (
                loaded_order.created_at,
                loaded_order.updated_at,
                loaded_order.items[0].created_at,
                loaded_order.status_events[0].created_at,
                loaded_conf.created_at,
                loaded_conf.expires_at,
                loaded_conf.consumed_at,
            ):
                assert ts is not None and ts.tzinfo is not None
                assert ts.utcoffset() == timedelta(0)

            serialized = OrderResponse.model_validate(loaded_order).model_dump(mode="json")
            assert serialized["created_at"].endswith(("Z", "+00:00"))
            assert "user_id" not in serialized
    finally:
        engine.dispose()


# --- Order & OrderItem CHECK and UNIQUE constraints ---


def test_order_check_and_source_cart_unique_constraints(db_session: Session) -> None:
    user, rest, _, _, cart = _seed_basics(db_session)

    # Invalid status
    db_session.add(_make_order(user, rest, status="PENDING"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Non-positive subtotal/total
    db_session.add(_make_order(user, rest, subtotal=0, total=0))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # total != subtotal
    db_session.add(_make_order(user, rest, subtotal=200, total=250))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Negative eta_minutes
    db_session.add(_make_order(user, rest, eta_minutes=-1))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Duplicate source_cart_id rejected
    db_session.add(_make_order(user, rest, cart))
    db_session.commit()
    db_session.add(_make_order(user, rest, cart))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_order_item_constraints_and_duplicate_dish(db_session: Session) -> None:
    user, rest, dish1, _, cart = _seed_basics(db_session)
    order = _make_order(user, rest, cart)
    db_session.add(order)
    db_session.commit()

    # Bad quantities (0, 51), bad unit price, bad line total
    bad_items = [
        dict(dish_name_snapshot="D", unit_price_snapshot=100, quantity=0, line_total=0),
        dict(dish_name_snapshot="D", unit_price_snapshot=100, quantity=51, line_total=5100),
        dict(dish_name_snapshot="D", unit_price_snapshot=0, quantity=1, line_total=0),
        dict(dish_name_snapshot="D", unit_price_snapshot=100, quantity=2, line_total=150),
    ]
    for kwargs in bad_items:
        db_session.add(OrderItem(order_id=order.id, dish_id=dish1.id, **kwargs))
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()

    # Duplicate (order_id, dish_id)
    db_session.add(
        OrderItem(
            order_id=order.id,
            dish_id=dish1.id,
            dish_name_snapshot="Masala Dosa",
            unit_price_snapshot=150,
            quantity=1,
            line_total=150,
        )
    )
    db_session.commit()
    db_session.add(
        OrderItem(
            order_id=order.id,
            dish_id=dish1.id,
            dish_name_snapshot="Masala Dosa",
            unit_price_snapshot=150,
            quantity=2,
            line_total=300,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


# --- OrderConfirmation constraints (consumed/order pair & high-value approval) ---


def test_confirmation_consumed_order_pair_constraint(db_session: Session) -> None:
    user, rest, _, _, cart = _seed_basics(db_session)
    order = _make_order(user, rest, cart)
    db_session.add(order)
    db_session.commit()

    # Valid unconsumed pair (NULL, NULL)
    db_session.add(
        OrderConfirmation(
            user_id=user.id,
            cart_id=cart.id,
            cart_version=1,
            token_hash=HASH_A,
            cart_fingerprint=HASH_B,
            total_snapshot=360,
            requires_extra_confirmation=False,
            preview_snapshot={},
            consumed_at=None,
            order_id=None,
        )
    )
    db_session.commit()

    # Valid consumed pair (NOT NULL, NOT NULL)
    db_session.add(
        OrderConfirmation(
            user_id=user.id,
            cart_id=cart.id,
            cart_version=1,
            token_hash=HASH_C,
            cart_fingerprint=HASH_B,
            total_snapshot=360,
            requires_extra_confirmation=False,
            preview_snapshot={},
            consumed_at=NOW_UTC,
            order_id=order.id,
        )
    )
    db_session.commit()

    # Invalid: consumed_at set while order_id is NULL
    db_session.add(
        OrderConfirmation(
            user_id=user.id,
            cart_id=cart.id,
            cart_version=1,
            token_hash="e" * 64,
            cart_fingerprint=HASH_B,
            total_snapshot=360,
            requires_extra_confirmation=False,
            preview_snapshot={},
            consumed_at=NOW_UTC,
            order_id=None,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Invalid: order_id set while consumed_at is NULL
    order2 = _make_order(user, rest)
    db_session.add(order2)
    db_session.commit()
    db_session.add(
        OrderConfirmation(
            user_id=user.id,
            cart_id=cart.id,
            cart_version=1,
            token_hash="f" * 64,
            cart_fingerprint=HASH_B,
            total_snapshot=360,
            requires_extra_confirmation=False,
            preview_snapshot={},
            consumed_at=None,
            order_id=order2.id,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_confirmation_high_value_approval_constraint(db_session: Session) -> None:
    user, _, _, _, cart = _seed_basics(db_session)

    # Valid: high-value before approval
    hv_pending = OrderConfirmation(
        user_id=user.id,
        cart_id=cart.id,
        cart_version=1,
        token_hash=HASH_A,
        cart_fingerprint=HASH_B,
        total_snapshot=2500,
        requires_extra_confirmation=True,
        preview_snapshot={"total": 2500},
        high_value_challenge_hash=HASH_C,
        high_value_approved_at=None,
    )
    db_session.add(hv_pending)
    db_session.commit()

    # Valid: high-value after approval
    hv_pending.high_value_approved_at = NOW_UTC
    db_session.commit()

    # Invalid combinations
    invalid_cases = [
        # requires_extra_confirmation=False with challenge hash
        dict(token_hash="1" * 64, requires_extra_confirmation=False, high_value_challenge_hash=HASH_D, high_value_approved_at=None),
        # requires_extra_confirmation=False with approved_at
        dict(token_hash="2" * 64, requires_extra_confirmation=False, high_value_challenge_hash=None, high_value_approved_at=NOW_UTC),
        # requires_extra_confirmation=True missing challenge hash
        dict(token_hash="3" * 64, requires_extra_confirmation=True, high_value_challenge_hash=None, high_value_approved_at=None),
        # requires_extra_confirmation=True missing challenge hash even with approved_at
        dict(token_hash="4" * 64, requires_extra_confirmation=True, high_value_challenge_hash=None, high_value_approved_at=NOW_UTC),
    ]
    for kwargs in invalid_cases:
        db_session.add(
            OrderConfirmation(
                user_id=user.id,
                cart_id=cart.id,
                cart_version=1,
                cart_fingerprint=HASH_B,
                total_snapshot=2500,
                preview_snapshot={},
                **kwargs,
            )
        )
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()


# --- OrderStatusEvent transition graph & uniqueness ---


@pytest.mark.parametrize(
    ("prev_status", "new_status"),
    [
        (None, "PLACED"),
        ("PLACED", "ACCEPTED"),
        ("PLACED", "CANCELLED"),
        ("ACCEPTED", "PREPARING"),
        ("ACCEPTED", "CANCELLED"),
        ("PREPARING", "OUT_FOR_DELIVERY"),
        ("OUT_FOR_DELIVERY", "DELIVERED"),
    ],
)
def test_status_event_allows_valid_transitions(
    db_session: Session,
    prev_status: str | None,
    new_status: str,
) -> None:
    user, rest, _, _, cart = _seed_basics(db_session)
    order = _make_order(user, rest, cart)
    db_session.add(order)
    db_session.commit()

    db_session.add(
        OrderStatusEvent(
            order_id=order.id,
            previous_status=prev_status,
            new_status=new_status,
            actor="simulator" if prev_status is not None else "user",
        )
    )
    db_session.commit()


@pytest.mark.parametrize(
    ("prev_status", "new_status"),
    [
        (None, "ACCEPTED"),
        (None, "CANCELLED"),
        ("PLACED", "PREPARING"),
        ("PLACED", "DELIVERED"),
        ("ACCEPTED", "OUT_FOR_DELIVERY"),
        ("PREPARING", "CANCELLED"),
        ("PREPARING", "ACCEPTED"),
        ("OUT_FOR_DELIVERY", "CANCELLED"),
        ("DELIVERED", "CANCELLED"),
        ("DELIVERED", "PLACED"),
        ("CANCELLED", "PLACED"),
    ],
)
def test_status_event_rejects_invalid_transitions(
    db_session: Session,
    prev_status: str | None,
    new_status: str,
) -> None:
    user, rest, _, _, cart = _seed_basics(db_session)
    order = _make_order(user, rest, cart)
    db_session.add(order)
    db_session.commit()

    db_session.add(
        OrderStatusEvent(
            order_id=order.id,
            previous_status=prev_status,
            new_status=new_status,
            actor="system",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_status_event_single_initial_duplicate_transition_and_actor(db_session: Session) -> None:
    user, rest, _, _, cart = _seed_basics(db_session)
    order = _make_order(user, rest, cart)
    db_session.add(order)
    db_session.commit()

    db_session.add(OrderStatusEvent(order_id=order.id, previous_status=None, new_status="PLACED", actor="user"))
    db_session.commit()

    # Duplicate initial NULL -> PLACED event rejected by partial unique index.
    db_session.add(OrderStatusEvent(order_id=order.id, previous_status=None, new_status="PLACED", actor="system"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Duplicate non-initial transition rejected by unique constraint.
    db_session.add(OrderStatusEvent(order_id=order.id, previous_status="PLACED", new_status="ACCEPTED", actor="simulator"))
    db_session.commit()
    db_session.add(OrderStatusEvent(order_id=order.id, previous_status="PLACED", new_status="ACCEPTED", actor="simulator"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Invalid actor rejected.
    db_session.add(OrderStatusEvent(order_id=order.id, previous_status="ACCEPTED", new_status="PREPARING", actor="ai_agent"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


# --- Deletion cascades & RESTRICT protections ---


def test_order_delete_cascades_items_events_and_paired_confirmation(db_session: Session) -> None:
    user, rest, dish1, _, cart = _seed_basics(db_session)
    order = _make_order(user, rest, cart)
    db_session.add(order)
    db_session.flush()
    db_session.add(
        OrderItem(
            order_id=order.id,
            dish_id=dish1.id,
            dish_name_snapshot=dish1.name,
            unit_price_snapshot=dish1.price,
            quantity=1,
            line_total=150,
        )
    )
    db_session.add(OrderStatusEvent(order_id=order.id, previous_status=None, new_status="PLACED", actor="user"))
    db_session.add(
        OrderConfirmation(
            user_id=user.id,
            cart_id=cart.id,
            cart_version=1,
            token_hash=HASH_A,
            cart_fingerprint=HASH_B,
            total_snapshot=360,
            requires_extra_confirmation=False,
            preview_snapshot={},
            consumed_at=NOW_UTC,
            order_id=order.id,
        )
    )
    # Separate unconsumed confirmation for same cart must remain untouched when order is deleted.
    unconsumed = OrderConfirmation(
        user_id=user.id,
        cart_id=cart.id,
        cart_version=2,
        token_hash=HASH_C,
        cart_fingerprint=HASH_B,
        total_snapshot=360,
        requires_extra_confirmation=False,
        preview_snapshot={},
    )
    db_session.add(unconsumed)
    db_session.commit()

    # RESTRICT: deleting referenced dish or restaurant must fail.
    with pytest.raises(IntegrityError):
        db_session.execute(text("DELETE FROM dishes WHERE id = :did"), {"did": "D0001"})
        db_session.commit()
    db_session.rollback()

    with pytest.raises(IntegrityError):
        db_session.execute(text("DELETE FROM restaurants WHERE id = :rid"), {"rid": "R001"})
        db_session.commit()
    db_session.rollback()

    # Raw SQL DELETE on orders cascades to order_items, order_status_events, and paired confirmation.
    db_session.execute(text("DELETE FROM orders WHERE id = :oid"), {"oid": order.id})
    db_session.commit()
    assert db_session.scalars(select(OrderItem)).all() == []
    assert db_session.scalars(select(OrderStatusEvent)).all() == []
    remaining_confs = db_session.scalars(select(OrderConfirmation)).all()
    assert [c.id for c in remaining_confs] == [unconsumed.id]


def test_user_delete_cascades_cleanly_through_orders_carts_and_confirmations(db_session: Session) -> None:
    user, rest, dish1, _, cart = _seed_basics(db_session)
    order = _make_order(user, rest, cart)
    db_session.add(order)
    db_session.flush()
    db_session.add(
        OrderItem(
            order_id=order.id,
            dish_id=dish1.id,
            dish_name_snapshot=dish1.name,
            unit_price_snapshot=dish1.price,
            quantity=1,
            line_total=150,
        )
    )
    db_session.add(OrderStatusEvent(order_id=order.id, previous_status=None, new_status="PLACED", actor="user"))
    db_session.add(
        OrderConfirmation(
            user_id=user.id,
            cart_id=cart.id,
            cart_version=1,
            token_hash=HASH_A,
            cart_fingerprint=HASH_B,
            total_snapshot=360,
            requires_extra_confirmation=False,
            preview_snapshot={},
            consumed_at=NOW_UTC,
            order_id=order.id,
        )
    )
    db_session.commit()

    db_session.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": user.id})
    db_session.commit()

    assert db_session.scalars(select(Order)).all() == []
    assert db_session.scalars(select(OrderItem)).all() == []
    assert db_session.scalars(select(OrderStatusEvent)).all() == []
    assert db_session.scalars(select(OrderConfirmation)).all() == []
    assert db_session.scalars(select(Cart)).all() == []
    # Menu remains intact.
    assert db_session.get(Restaurant, "R001") is not None
    assert db_session.get(Dish, "D0001") is not None


# --- Config & Pydantic v2 schema validation ---


def test_confirmation_ttl_setting_default_and_validation() -> None:
    assert Settings().confirmation_ttl_seconds == 300
    assert Settings(confirmation_ttl_seconds=120).confirmation_ttl_seconds == 120
    with pytest.raises(ValidationError):
        Settings(confirmation_ttl_seconds=0)


def test_order_schemas_strictness_and_no_secret_hash_exposure() -> None:
    assert CANCELLABLE_ORDER_STATUSES == frozenset({"PLACED", "ACCEPTED"})
    assert ALLOWED_ORDER_TRANSITIONS["DELIVERED"] == frozenset()
    assert ALLOWED_ORDER_TRANSITIONS["CANCELLED"] == frozenset()

    ok_place = OrderPlaceRequest(confirmation_id="  cnf_abc123  ")
    assert ok_place.confirmation_id == "cnf_abc123"

    # Reject AI approval booleans, user_id, price overrides, and missing fields.
    for bad_payload in (
        {"confirmation_id": "cnf_abc", "confirm_high_value": True},
        {"confirmation_id": "cnf_abc", "user_id": "u1"},
        {"confirmation_id": "cnf_abc", "price": 1},
        {"confirmation_id": ""},
        {},
    ):
        with pytest.raises(ValidationError):
            OrderPlaceRequest.model_validate(bad_payload)

    ok_approve = OrderHighValueApproveRequest(confirmation_ref="ref-1", challenge="hvc_1")
    assert ok_approve.challenge == "hvc_1"
    with pytest.raises(ValidationError):
        OrderHighValueApproveRequest.model_validate({"confirmation_ref": "ref-1"})
    with pytest.raises(ValidationError):
        OrderHighValueApproveRequest.model_validate(
            {"confirmation_ref": "ref-1", "challenge": "hvc_1", "approved": True}
        )

    assert OrderCancelRequest().reason is None
    assert OrderCancelRequest(reason="  Changed mind  ").reason == "Changed mind"
    with pytest.raises(ValidationError):
        OrderCancelRequest(reason="x" * 301)
    with pytest.raises(ValidationError):
        OrderCancelRequest.model_validate({"reason": "ok", "status": "CANCELLED"})

    # Ensure no public response schema exposes internal hashes or user_id.
    forbidden = {"token_hash", "high_value_challenge_hash", "cart_fingerprint", "password_hash", "user_id"}
    for schema_cls in (
        OrderPreviewResponse,
        OrderPreviewItemResponse,
        OrderConfirmationViewResponse,
        OrderHighValueApprovalResponse,
        OrderItemResponse,
        OrderStatusEventResponse,
        OrderResponse,
        OrderListResponse,
    ):
        assert forbidden.isdisjoint(schema_cls.model_fields.keys()), schema_cls.__name__

    preview = OrderPreviewResponse(
        cart_id="c1",
        cart_version=1,
        restaurant_id="R001",
        items=[OrderPreviewItemResponse(dish_id="D0001", name="Dosa", quantity=2, unit_price=150, line_total=300)],
        subtotal=300,
        total=300,
        delivery_address="12 MG Road",
        delivery_city="Bengaluru",
        eta_minutes=20,
        eta_basis="city_centroid_fallback",
        requires_extra_confirmation=False,
        confirmation_id="cnf_123",
        expires_at=NOW_UTC,
        warnings=[],
        validation_errors=[],
    )
    assert preview.approval_url is None
