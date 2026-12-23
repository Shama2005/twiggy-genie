"""Phase 2B Checkpoint 2 tests: Cart/CartItem ORM constraints and commerce schemas."""

from collections.abc import Generator
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import Base
from app.db.models import Cart, CartItem, Dish, Profile, Restaurant, User
from app.db.session import build_engine
from app.schemas.commerce import (
    CartItemCreateRequest,
    CartItemResponse,
    CartItemUpdateRequest,
    CartPreviewItemResponse,
    CartPreviewResponse,
    CartResponse,
)


@pytest.fixture()
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    db_file = tmp_path / "test_carts.db"
    engine = build_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_basics(session: Session) -> tuple[User, User, Restaurant, Dish, Dish]:
    alice = User(email="alice@cart.test", password_hash="hashed-a", profile=Profile(name="Alice"))
    bob = User(email="bob@cart.test", password_hash="hashed-b", profile=Profile(name="Bob"))
    rest = Restaurant(
        id="R001",
        name="Chaat Hub 1",
        city="Bengaluru",
        cuisine="South Indian",
        description="Fresh South Indian.",
        lat=12.97,
        lng=77.59,
        rating=4.5,
        open_hours="10:00-23:00",
        is_open=True,
        price_band=2,
    )
    dish1 = Dish(
        id="D0001",
        restaurant_id="R001",
        name="Masala Dosa",
        veg_type="veg",
        jain_friendly=False,
        spice_level=3,
        allergens=[],
        allergens_known=True,
        price=150,
        prep_minutes=15,
        rating=4.3,
    )
    dish2 = Dish(
        id="D0002",
        restaurant_id="R001",
        name="Idli Sambar",
        veg_type="veg",
        jain_friendly=True,
        spice_level=1,
        allergens=[],
        allergens_known=True,
        price=100,
        prep_minutes=10,
        rating=4.4,
    )
    session.add_all([alice, bob, rest, dish1, dish2])
    session.commit()
    return alice, bob, rest, dish1, dish2


# --- Database metadata & partial unique index ---


def test_cart_tables_and_partial_unique_index_registered(db_session: Session) -> None:
    insp = inspect(db_session.get_bind())
    tables = set(insp.get_table_names())
    assert {"carts", "cart_items"}.issubset(tables)

    cart_indexes = {idx["name"]: idx for idx in insp.get_indexes("carts")}
    assert "uq_carts_one_active_per_user" in cart_indexes
    assert cart_indexes["uq_carts_one_active_per_user"]["unique"] in (1, True)

    # Confirm partial WHERE clause compiles cleanly in SQLite metadata.
    index_obj = next(idx for idx in Cart.__table__.indexes if idx.name == "uq_carts_one_active_per_user")
    assert index_obj.dialect_options["sqlite"]["where"] is not None
    assert index_obj.dialect_options["postgresql"]["where"] is not None


def test_one_active_cart_per_user_enforced(db_session: Session) -> None:
    alice, bob, rest, _, _ = _seed_basics(db_session)

    # Empty active cart (restaurant_id=NULL) is allowed.
    c1 = Cart(user_id=alice.id, restaurant_id=None, status="ACTIVE")
    # Historical ORDERED and CLEARED carts do NOT conflict with the active cart.
    c_old1 = Cart(user_id=alice.id, restaurant_id=rest.id, status="ORDERED")
    c_old2 = Cart(user_id=alice.id, restaurant_id=rest.id, status="CLEARED")
    c_old3 = Cart(user_id=alice.id, restaurant_id=rest.id, status="ORDERED")
    # Different user CAN have their own ACTIVE cart simultaneously.
    c_bob = Cart(user_id=bob.id, restaurant_id=rest.id, status="ACTIVE")

    db_session.add_all([c1, c_old1, c_old2, c_old3, c_bob])
    db_session.commit()

    # Second ACTIVE cart for Alice must fail at DB level.
    db_session.add(Cart(user_id=alice.id, restaurant_id=rest.id, status="ACTIVE"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_cart_status_and_version_check_constraints(db_session: Session) -> None:
    alice, _, _, _, _ = _seed_basics(db_session)

    db_session.add(Cart(user_id=alice.id, status="PENDING"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    db_session.add(Cart(user_id=alice.id, status="ACTIVE", version=0))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_duplicate_dish_in_same_cart_rejected(db_session: Session) -> None:
    alice, bob, rest, dish1, _ = _seed_basics(db_session)
    c_alice = Cart(user_id=alice.id, restaurant_id=rest.id, status="ACTIVE")
    c_bob = Cart(user_id=bob.id, restaurant_id=rest.id, status="ACTIVE")
    db_session.add_all([c_alice, c_bob])
    db_session.commit()

    # Same dish in different carts is allowed.
    db_session.add(CartItem(cart_id=c_alice.id, dish_id=dish1.id, quantity=2))
    db_session.add(CartItem(cart_id=c_bob.id, dish_id=dish1.id, quantity=1))
    db_session.commit()

    # Duplicate dish in Alice's cart must fail at DB level.
    db_session.add(CartItem(cart_id=c_alice.id, dish_id=dish1.id, quantity=3))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


@pytest.mark.parametrize("bad_qty", [0, -1, 51])
def test_cart_item_quantity_check_constraint(db_session: Session, bad_qty: int) -> None:
    alice, _, rest, dish1, _ = _seed_basics(db_session)
    cart = Cart(user_id=alice.id, restaurant_id=rest.id, status="ACTIVE")
    db_session.add(cart)
    db_session.commit()

    db_session.add(CartItem(cart_id=cart.id, dish_id=dish1.id, quantity=bad_qty))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_cart_and_cart_item_foreign_key_behaviors(db_session: Session) -> None:
    alice, _, rest, dish1, dish2 = _seed_basics(db_session)
    cart = Cart(user_id=alice.id, restaurant_id=rest.id, status="ACTIVE")
    db_session.add(cart)
    db_session.commit()
    item1 = CartItem(cart_id=cart.id, dish_id=dish1.id, quantity=1)
    item2 = CartItem(cart_id=cart.id, dish_id=dish2.id, quantity=50)
    db_session.add_all([item1, item2])
    db_session.commit()

    # RESTRICT: deleting dish referenced by cart item must fail.
    db_session.delete(dish1)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # RESTRICT: deleting restaurant referenced by cart must fail.
    rest_reloaded = db_session.get(Restaurant, "R001")
    assert rest_reloaded is not None
    db_session.delete(rest_reloaded)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # CASCADE: deleting cart deletes its items (leaving dish & restaurant intact).
    cart_reloaded = db_session.get(Cart, cart.id)
    assert cart_reloaded is not None
    db_session.delete(cart_reloaded)
    db_session.commit()
    assert db_session.scalars(select(CartItem)).all() == []
    assert db_session.get(Dish, "D0001") is not None

    # CASCADE: deleting user deletes their carts and items.
    new_cart = Cart(user_id=alice.id, restaurant_id=rest.id, status="ACTIVE")
    db_session.add(new_cart)
    db_session.commit()
    db_session.add(CartItem(cart_id=new_cart.id, dish_id="D0001", quantity=2))
    db_session.commit()

    alice_reloaded = db_session.get(User, alice.id)
    assert alice_reloaded is not None
    db_session.delete(alice_reloaded)
    db_session.commit()
    assert db_session.scalars(select(Cart)).all() == []
    assert db_session.scalars(select(CartItem)).all() == []


# --- Pydantic schema validation & ORM serialization ---


def test_cart_request_schemas_quantity_bounds_and_strictness() -> None:
    ok_create = CartItemCreateRequest(dish_id=" D0001 ", quantity=50)
    assert ok_create.dish_id == "D0001"
    assert ok_create.quantity == 50

    ok_default = CartItemCreateRequest(dish_id="D0002")
    assert ok_default.quantity == 1

    ok_update = CartItemUpdateRequest(quantity=1)
    assert ok_update.quantity == 1

    for bad_qty in (0, -2, 51, True, False, 2.5, "2"):
        with pytest.raises(ValidationError):
            CartItemCreateRequest(dish_id="D0001", quantity=bad_qty)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            CartItemUpdateRequest(quantity=bad_qty)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "extra_payload",
    [
        {"dish_id": "D0001", "quantity": 1, "user_id": "other-user"},
        {"dish_id": "D0001", "quantity": 1, "cart_id": "other-cart"},
        {"dish_id": "D0001", "quantity": 1, "price": 1},
        {"dish_id": "D0001", "quantity": 1, "unit_price": 1},
    ],
)
def test_cart_create_request_rejects_unexpected_fields(extra_payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CartItemCreateRequest.model_validate(extra_payload)


def test_cart_update_request_rejects_unexpected_fields() -> None:
    with pytest.raises(ValidationError):
        CartItemUpdateRequest.model_validate({"quantity": 2, "price": 1})
    with pytest.raises(ValidationError):
        CartItemUpdateRequest.model_validate({"quantity": 2, "user_id": "other"})


def test_cart_orm_response_serialization_and_preview_schema(db_session: Session) -> None:
    alice, _, rest, dish1, _ = _seed_basics(db_session)
    cart = Cart(user_id=alice.id, restaurant_id=rest.id, status="ACTIVE", version=2)
    db_session.add(cart)
    db_session.commit()
    item = CartItem(cart_id=cart.id, dish_id=dish1.id, quantity=3)
    db_session.add(item)
    db_session.commit()
    db_session.refresh(cart)

    item_resp = CartItemResponse.model_validate(item)
    assert item_resp.dish_id == "D0001"
    assert item_resp.quantity == 3
    assert item_resp.cart_id == cart.id

    cart_resp = CartResponse.model_validate(cart)
    assert cart_resp.id == cart.id
    assert cart_resp.restaurant_id == "R001"
    assert cart_resp.status == "ACTIVE"
    assert cart_resp.version == 2
    assert len(cart_resp.items) == 1
    assert cart_resp.items[0].dish_id == "D0001"

    preview = CartPreviewResponse(
        cart_id=cart.id,
        cart_version=cart.version,
        restaurant_id=cart.restaurant_id,
        items=[
            CartPreviewItemResponse(
                dish_id="D0001",
                name="Masala Dosa",
                quantity=3,
                unit_price=150,
                line_total=450,
            )
        ],
        subtotal=450,
        total=450,
        eta_minutes=25,
        eta_basis="city_centroid_fallback",
        requires_extra_confirmation=False,
        warnings=[],
        validation_errors=[],
    )
    assert preview.subtotal == preview.total == 450
    assert "delivery_fee" not in preview.model_dump()


def test_cart_timestamps_round_trip_as_utc_aware_in_fresh_session(tmp_path: Path) -> None:
    db_file = tmp_path / "test_tz.db"
    engine = build_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

    try:
        with TestingSessionLocal() as write_session:
            alice, _, rest, dish1, _ = _seed_basics(write_session)
            cart = Cart(user_id=alice.id, restaurant_id=rest.id, status="ACTIVE")
            write_session.add(cart)
            write_session.commit()
            item = CartItem(cart_id=cart.id, dish_id=dish1.id, quantity=1)
            write_session.add(item)
            write_session.commit()
            cart_id = cart.id
            item_id = item.id

        with TestingSessionLocal() as read_session:
            loaded_cart = read_session.get(Cart, cart_id)
            loaded_item = read_session.get(CartItem, item_id)
            assert loaded_cart is not None
            assert loaded_item is not None

            for ts in (
                loaded_cart.created_at,
                loaded_cart.updated_at,
                loaded_item.created_at,
                loaded_item.updated_at,
            ):
                assert ts.tzinfo is not None
                assert ts.utcoffset() is not None
                assert ts.utcoffset().total_seconds() == 0

            serialized = CartResponse.model_validate(loaded_cart).model_dump(mode="json")
            assert serialized["created_at"].endswith(("Z", "+00:00"))
            assert serialized["updated_at"].endswith(("Z", "+00:00"))
    finally:
        engine.dispose()


def test_empty_cart_blocks_restaurant_deletion_via_restrict_fk(db_session: Session) -> None:
    user = User(email="solo@cart.test", password_hash="hashed", profile=Profile(name="Solo"))
    restaurant = Restaurant(
        id="R099",
        name="Isolated Kitchen",
        city="Bengaluru",
        cuisine="South Indian",
        description="No dishes here.",
        lat=12.97,
        lng=77.59,
        rating=4.0,
        open_hours="10:00-23:00",
        is_open=True,
        price_band=1,
    )
    db_session.add_all([user, restaurant])
    db_session.commit()

    empty_cart = Cart(user_id=user.id, restaurant_id=restaurant.id, status="ACTIVE")
    db_session.add(empty_cart)
    db_session.commit()

    # Confirm zero dishes and zero cart items reference this restaurant.
    assert db_session.scalars(select(Dish).where(Dish.restaurant_id == "R099")).all() == []
    assert db_session.scalars(select(CartItem)).all() == []

    # Direct SQL DELETE isolates the DB-level ON DELETE RESTRICT FK on carts.restaurant_id.
    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
        db_session.execute(text("DELETE FROM restaurants WHERE id = :rid"), {"rid": "R099"})
        db_session.commit()
    db_session.rollback()

    assert db_session.get(Restaurant, "R099") is not None
    assert db_session.get(Cart, empty_cart.id) is not None
