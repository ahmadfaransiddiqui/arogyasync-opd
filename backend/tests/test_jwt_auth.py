import uuid
import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="function")
def client():
    with TestClient(app) as c:
        yield c


def test_jwt_missing_and_malformed_401(client):
    unauth = client.get("/queue/CLINIC-01")
    assert unauth.status_code == 401

    bad_bearer = client.get(
        "/queue/CLINIC-01",
        headers={"Authorization": "Bearer invalid.jwt.token"},
    )
    assert bad_bearer.status_code == 401


def test_staff_login_invalid_credentials_401(client):
    resp = client.post(
        "/auth/token",
        json={
            "username": f"nonexistent_{uuid.uuid4().hex[:8]}",
            "password": "WrongPassword123!",
            "expires_minutes": 60,
        },
    )
    assert resp.status_code in (401, 403, 404)


def test_staff_login_validation_422_on_short_expires(client):
    resp = client.post(
        "/auth/token",
        json={
            "username": "nurse_01",
            "password": "password123",
            "expires_minutes": -1,
        },
    )
    assert resp.status_code == 422
