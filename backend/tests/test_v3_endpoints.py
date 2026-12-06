import uuid
import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_v3_lookup_404_when_missing(client):
    resp = client.get("/v3/patients/lookup", params={"uhid": "NONEXISTENT-UHID-999999"})
    assert resp.status_code == 404


def test_v3_patient_history_404_when_missing(client):
    resp = client.get(f"/v3/patients/{uuid.uuid4()}/history")
    assert resp.status_code == 404


def test_v3_pharmacy_6m_404_when_missing(client):
    resp = client.get("/v3/pharmacy/prescriptions-6m", params={"mobile_number": "0000000000"})
    assert resp.status_code == 404


def test_v3_reorder_auth_or_404_when_missing(client):
    resp = client.post(
        f"/v3/prescriptions/{uuid.uuid4()}/reorder",
        json={"confirmed_days": 10},
    )
    assert resp.status_code in (401, 403, 404)
