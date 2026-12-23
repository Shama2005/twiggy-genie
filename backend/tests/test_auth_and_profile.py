"""Phase 2A tests: signup, login, hashing, JWT auth, profiles, eval tokens, and isolation."""

from collections.abc import Generator
from datetime import timedelta
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password, verify_password
from app.db.base import Base
from app.db.models import User
from app.db.session import build_engine, get_db
from app.main import app


@pytest.fixture()
def auth_client(tmp_path: Path) -> Generator[tuple[TestClient, Session], None, None]:
    db_file = tmp_path / "test_auth.db"
    engine = build_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    session = TestingSessionLocal()

    def _override_get_db() -> Generator[Session, None, None]:
        yield session

    app.dependency_overrides[get_db] = _override_get_db
    client = TestClient(app)
    try:
        yield client, session
    finally:
        app.dependency_overrides.clear()
        session.close()
        engine.dispose()


def _signup(
    client: TestClient,
    *,
    email: str = "alice@example.com",
    password: str = "StrongPass123!",
    name: str = "Alice",
    address: str = "12 MG Road, Bengaluru",
    city: str = "Bengaluru",
    diet: str = "veg",
    allergens: list[str] | None = None,
    default_budget: float = 500,
) -> dict[str, object]:
    resp = client.post(
        "/api/auth/signup",
        json={
            "email": email,
            "password": password,
            "name": name,
            "address": address,
            "city": city,
            "diet": diet,
            "allergens": allergens if allergens is not None else ["peanut"],
            "default_budget": default_budget,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_successful_signup_hashes_password_and_hides_hash(
    auth_client: tuple[TestClient, Session]
) -> None:
    client, session = auth_client
    data = _signup(client, email="Alice@Example.com", allergens=["Peanut", "peanut", "dairy"])

    assert data["token_type"] == "bearer"
    assert isinstance(data["token"], str) and len(data["token"]) > 20
    assert "password_hash" not in data["user"]
    assert "password" not in data["user"]
    assert data["user"]["email"] == "alice@example.com"
    assert data["user"]["is_eval_user"] is False
    assert data["user"]["profile"]["name"] == "Alice"
    assert data["user"]["profile"]["allergens"] == ["dairy", "peanut"]

    user_in_db = session.get(User, data["user"]["id"])
    assert user_in_db is not None
    assert user_in_db.password_hash != "StrongPass123!"
    assert user_in_db.password_hash.startswith("$argon2")
    assert verify_password("StrongPass123!", user_in_db.password_hash) is True
    assert verify_password("WrongPass!", user_in_db.password_hash) is False


def test_duplicate_account_rejected_case_insensitively(
    auth_client: tuple[TestClient, Session]
) -> None:
    client, _ = auth_client
    _signup(client, email="dup@example.com")

    dup = client.post(
        "/api/auth/signup",
        json={
            "email": "DUP@example.com",
            "password": "AnotherPassword123!",
            "name": "Duplicate User",
        },
    )
    assert dup.status_code == 409


def test_successful_login_and_invalid_password_rejected(
    auth_client: tuple[TestClient, Session]
) -> None:
    client, _ = auth_client
    _signup(client, email="bob@example.com", password="CorrectPassword9!")

    ok = client.post("/api/auth/login", json={"email": "BOB@example.com", "password": "CorrectPassword9!"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["token_type"] == "bearer"
    assert "password_hash" not in body["user"]

    bad_pw = client.post("/api/auth/login", json={"email": "bob@example.com", "password": "wrong"})
    assert bad_pw.status_code == 401
    assert bad_pw.json()["detail"] == "Invalid email or password."

    unknown_email = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong"})
    assert unknown_email.status_code == 401
    # Uniform message avoids leaking whether an email is registered.
    assert unknown_email.json()["detail"] == bad_pw.json()["detail"]


def test_unauthenticated_and_invalid_token_access_rejected(
    auth_client: tuple[TestClient, Session]
) -> None:
    client, _ = auth_client
    created = _signup(client, email="token@example.com")

    # Missing header
    assert client.get("/api/profile").status_code == 401
    assert client.patch("/api/profile", json={"name": "Nope"}).status_code == 401

    # Malformed token & wrong scheme
    assert client.get("/api/profile", headers={"Authorization": "Basic abc123"}).status_code == 401
    assert client.get("/api/profile", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401

    # Expired token
    expired = create_access_token(created["user"]["id"], expires_delta=timedelta(seconds=-5))
    assert client.get("/api/profile", headers={"Authorization": f"Bearer {expired}"}).status_code == 401

    # Token signed with wrong secret
    wrong_key = jwt.encode(
        {"sub": created["user"]["id"], "iat": 1, "exp": 9_999_999_999, "type": "access"},
        "completely-wrong-secret-key-for-testing-only",
        algorithm="HS256",
    )
    assert client.get("/api/profile", headers={"Authorization": f"Bearer {wrong_key}"}).status_code == 401

    # Token with wrong type claim
    settings = get_settings()
    wrong_type = jwt.encode(
        {"sub": created["user"]["id"], "iat": 1, "exp": 9_999_999_999, "type": "refresh"},
        settings.resolved_jwt_secret_key(),
        algorithm=settings.resolved_jwt_algorithm(),
    )
    assert client.get("/api/profile", headers={"Authorization": f"Bearer {wrong_type}"}).status_code == 401


def test_profile_retrieval_and_partial_updates(auth_client: tuple[TestClient, Session]) -> None:
    client, _ = auth_client
    signup = _signup(client, email="priya@example.com", name="Priya", diet="veg", allergens=["dairy"], default_budget=400)
    headers = {"Authorization": f"Bearer {signup['token']}"}

    fetched = client.get("/api/profile", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["profile"]["name"] == "Priya"
    assert fetched.json()["profile"]["diet"] == "veg"

    updated = client.patch(
        "/api/profile",
        headers=headers,
        json={
            "name": "Priya Sharma",
            "address": "42 Indiranagar, Bengaluru",
            "diet": "jain",
            "allergens": ["gluten", "Dairy"],
            "default_budget": 750.5,
        },
    )
    assert updated.status_code == 200
    prof = updated.json()["profile"]
    assert prof["name"] == "Priya Sharma"
    assert prof["address"] == "42 Indiranagar, Bengaluru"
    assert prof["city"] == "Bengaluru"  # Untouched field preserved
    assert prof["diet"] == "jain"
    assert prof["allergens"] == ["dairy", "gluten"]
    assert prof["default_budget"] == 750.5

    # Explicit null for non-nullable field is rejected.
    null_name = client.patch("/api/profile", headers=headers, json={"name": None})
    assert null_name.status_code == 422


def test_diet_allergen_budget_and_password_validation(
    auth_client: tuple[TestClient, Session]
) -> None:
    client, _ = auth_client

    # Invalid diet
    r_diet = client.post(
        "/api/auth/signup",
        json={"email": "x@example.com", "password": "StrongPassword1!", "name": "X", "diet": "keto"},
    )
    assert r_diet.status_code == 422

    # Unknown allergen
    r_alg = client.post(
        "/api/auth/signup",
        json={
            "email": "y@example.com",
            "password": "StrongPassword1!",
            "name": "Y",
            "allergens": ["kryptonite"],
        },
    )
    assert r_alg.status_code == 422

    # Non-positive budget
    r_budget = client.post(
        "/api/auth/signup",
        json={"email": "z@example.com", "password": "StrongPassword1!", "name": "Z", "default_budget": -100},
    )
    assert r_budget.status_code == 422

    # Short password
    r_pw = client.post(
        "/api/auth/signup",
        json={"email": "w@example.com", "password": "123", "name": "W"},
    )
    assert r_pw.status_code == 422

    # Invalid eval token diet
    r_eval = client.post(
        "/api/eval/token",
        json={"diet": "vegan", "allergens": [], "city": "Bengaluru", "budget": 500},
    )
    assert r_eval.status_code == 422


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_eval_token_creates_fresh_usable_user_for_all_diets(
    auth_client: tuple[TestClient, Session], diet: str
) -> None:
    client, session = auth_client
    payload = {"diet": diet, "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}

    first = client.post("/api/eval/token", json=payload)
    second = client.post("/api/eval/token", json=payload)

    assert first.status_code == 200
    assert second.status_code == 200
    t1 = first.json()["token"]
    t2 = second.json()["token"]
    id1 = first.json()["user_id"]
    id2 = second.json()["user_id"]

    # Every call creates a distinct fresh evaluation user.
    assert id1 != id2
    assert t1 != t2

    db_user = session.get(User, id1)
    assert db_user is not None
    assert db_user.is_eval_user is True
    assert db_user.password_hash.startswith("$argon2")

    # Token must work immediately as a Bearer token on authenticated endpoints.
    profile_resp = client.get("/api/profile", headers={"Authorization": f"Bearer {t1}"})
    assert profile_resp.status_code == 200
    body = profile_resp.json()
    assert body["id"] == id1
    assert body["is_eval_user"] is True
    assert body["profile"]["diet"] == diet
    assert body["profile"]["allergens"] == ["peanut"]
    assert body["profile"]["city"] == "Bengaluru"
    assert body["profile"]["default_budget"] == 500.0
    assert "password_hash" not in body


def test_user_data_isolation_and_mass_assignment_blocked(
    auth_client: tuple[TestClient, Session]
) -> None:
    client, _ = auth_client
    alice = _signup(client, email="alice@iso.com", name="Alice", diet="veg", allergens=["peanut"])
    bob = _signup(client, email="bob@iso.com", name="Bob", diet="nonveg", allergens=["shellfish"])
    eval_resp = client.post(
        "/api/eval/token",
        json={"diet": "jain", "allergens": ["dairy"], "city": "Mumbai", "budget": 650},
    ).json()

    h_alice = {"Authorization": f"Bearer {alice['token']}"}
    h_bob = {"Authorization": f"Bearer {bob['token']}"}
    h_eval = {"Authorization": f"Bearer {eval_resp['token']}"}

    # Updating Alice must not affect Bob or Eval user.
    patch_alice = client.patch("/api/profile", headers=h_alice, json={"name": "Alice Updated", "default_budget": 900})
    assert patch_alice.status_code == 200

    assert client.get("/api/profile", headers=h_alice).json()["profile"]["name"] == "Alice Updated"
    assert client.get("/api/profile", headers=h_bob).json()["profile"]["name"] == "Bob"
    assert client.get("/api/profile", headers=h_bob).json()["profile"]["diet"] == "nonveg"
    assert client.get("/api/profile", headers=h_eval).json()["profile"]["diet"] == "jain"
    assert client.get("/api/profile", headers=h_eval).json()["profile"]["city"] == "Mumbai"

    # Extra fields attempting to hijack another user_id or overwrite password_hash are rejected.
    hijack = client.patch(
        "/api/profile",
        headers=h_alice,
        json={"user_id": bob["user"]["id"], "name": "Hacked"},
    )
    assert hijack.status_code == 422

    pw_override = client.patch(
        "/api/profile",
        headers=h_alice,
        json={"password_hash": hash_password("AttackerPass1!")},
    )
    assert pw_override.status_code == 422


def test_production_requires_real_jwt_secret() -> None:
    prod_missing = Settings(app_env="production", jwt_secret_key=None)
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY must be set"):
        prod_missing.resolved_jwt_secret_key()

    prod_placeholder = Settings(app_env="production", jwt_secret_key="replace-with-a-strong-random-secret")
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY must be set"):
        prod_placeholder.resolved_jwt_secret_key()

    bad_alg = Settings(app_env="development", jwt_algorithm="none")
    with pytest.raises(RuntimeError, match="Unsupported JWT_ALGORITHM"):
        bad_alg.resolved_jwt_algorithm()
