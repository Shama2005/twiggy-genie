"""Tests for strict single-origin CORS middleware configuration."""

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


def test_cors_allows_configured_frontend_origin(client: TestClient) -> None:
    frontend_origin = get_settings().resolved_frontend_origin()
    response = client.get("/health", headers={"Origin": frontend_origin})

    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == frontend_origin
    assert response.headers.get("access-control-allow-credentials") == "true"
    assert response.headers.get("access-control-allow-origin") != "*"


def test_cors_rejects_foreign_origin(client: TestClient) -> None:
    foreign_origin = "https://evil.example"
    response = client.get("/health", headers={"Origin": foreign_origin})

    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") is None


def test_cors_preflight_allows_required_methods_and_headers(client: TestClient) -> None:
    frontend_origin = get_settings().resolved_frontend_origin()
    response = client.options(
        "/api/orders/confirm-high-value",
        headers={
            "Origin": frontend_origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type, X-Approval-Action",
        },
    )

    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == frontend_origin
    assert response.headers.get("access-control-allow-credentials") == "true"

    allowed_methods = {
        m.strip().upper()
        for m in response.headers.get("access-control-allow-methods", "").split(",")
        if m.strip()
    }
    assert {"GET", "POST", "PATCH", "DELETE", "OPTIONS"}.issubset(allowed_methods)
    assert "*" not in allowed_methods

    allowed_headers = {
        h.strip().lower()
        for h in response.headers.get("access-control-allow-headers", "").split(",")
        if h.strip()
    }
    assert {"authorization", "content-type", "x-approval-action"}.issubset(allowed_headers)
    assert "*" not in allowed_headers


def test_cors_preflight_rejects_foreign_origin(client: TestClient) -> None:
    response = client.options(
        "/api/profile",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "PATCH",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )

    assert response.status_code == 400
    assert response.headers.get("access-control-allow-origin") is None


def test_cors_preflight_rejects_disallowed_header(client: TestClient) -> None:
    frontend_origin = get_settings().resolved_frontend_origin()
    response = client.options(
        "/api/profile",
        headers={
            "Origin": frontend_origin,
            "Access-Control-Request-Method": "PATCH",
            "Access-Control-Request-Headers": "X-Unexpected-Header",
        },
    )

    assert response.status_code == 400
    assert "x-unexpected-header" not in response.headers.get(
        "access-control-allow-headers", ""
    ).lower()
