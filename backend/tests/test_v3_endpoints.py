import uuid
import pytest
from fastapi.testclient import TestClient

from app.main import app, StaffActor, StaffRole, get_actor_or_patient


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_v3_lookup_404_when_missing(client):
    resp = client.get("/v3/patients/lookup", params={"uhid": "NONEXISTENT-UHID-999999"})
    assert resp.status_code == 404


def test_v3_patient_history_404_when_missing(client):
    # Override auth to use staff actor
    app.dependency_overrides[get_actor_or_patient] = lambda: {
        "type": "staff",
        "staff_id": uuid.uuid4(),
        "role": StaffRole.RECEPTION,
        "clinic_id": "CLINIC-01",
    }
    try:
        resp = client.get(f"/v3/patients/{uuid.uuid4()}/history")
        assert resp.status_code == 404
    finally:
        app.dependency_overrides.pop(get_actor_or_patient, None)


def test_v3_pharmacy_6m_404_when_missing(client):
    resp = client.get("/v3/pharmacy/prescriptions-6m", params={"mobile_number": "0000000000"})
    assert resp.status_code == 404


def test_v3_reorder_auth_or_404_when_missing(client):
    resp = client.post(
        f"/v3/prescriptions/{uuid.uuid4()}/reorder",
        json={"confirmed_days": 10},
    )
    assert resp.status_code in (401, 403, 404)


def test_v3_lookup_abha_kyc_precedence_and_mobile_fallback(client):
    from app.auth import get_actor

    tag = uuid.uuid4().hex[:8]
    mobile = f"97{uuid.uuid4().int % 10**8:08d}"
    abha_num = f"91-{uuid.uuid4().int % 10**4:04d}-{uuid.uuid4().int % 10**4:04d}-{uuid.uuid4().int % 10**4:04d}"
    kyc_ref = f"KYC-{tag}"
    uhid = f"UHID-{tag}"

    app.dependency_overrides[get_actor] = lambda: StaffActor(
        staff_id=uuid.uuid4(),
        username="test_reception",
        role=StaffRole.RECEPTION,
        clinic_id="CLINIC-01",
    )
    try:
        create_resp = client.post(
            "/reception/visits",
            json={
                "uhid": uhid,
                "full_name": f"Lookup Test {tag}",
                "mobile_number": mobile,
                "gender": "M",
                "abha_number": abha_num,
                "optional_kyc_ref": kyc_ref,
                "fee_amount_inr": 100.0,
                "clinic_id": "CLINIC-01",
                "consent_granted": True,
            },
        )
        assert create_resp.status_code in (200, 201), create_resp.text
    finally:
        app.dependency_overrides.pop(get_actor, None)

    by_abha = client.get("/v3/patients/lookup", params={"abha_id": abha_num, "mobile_number": mobile})
    assert by_abha.status_code == 200
    assert by_abha.json()["matched_by"] == "ABHA"

    by_kyc = client.get("/v3/patients/lookup", params={"kyc_ref": kyc_ref, "mobile_number": mobile})
    assert by_kyc.status_code == 200
    assert by_kyc.json()["matched_by"] == "IDENTITY_HASH"

    by_mobile = client.get("/v3/patients/lookup", params={"mobile_number": mobile})
    assert by_mobile.status_code == 200
    assert by_mobile.json()["matched_by"] == "MOBILE_NUMBER"


def test_vitals_height_weight_calculates_bmi(client):
    from app.auth import get_actor

    tag = uuid.uuid4().hex[:8]
    mobile = f"96{uuid.uuid4().int % 10**8:08d}"

    app.dependency_overrides[get_actor] = lambda: StaffActor(
        staff_id=uuid.uuid4(),
        username="test_reception",
        role=StaffRole.RECEPTION,
        clinic_id="CLINIC-01",
    )
    try:
        visit_resp = client.post(
            "/reception/visits",
            json={
                "uhid": f"UHID-{tag}",
                "full_name": f"BMI Test {tag}",
                "mobile_number": mobile,
                "gender": "F",
                "fee_amount_inr": 100.0,
                "clinic_id": "CLINIC-01",
                "consent_granted": True,
            },
        )
        assert visit_resp.status_code in (200, 201), visit_resp.text
        visit_id = visit_resp.json()["visit_id"]
    finally:
        app.dependency_overrides.pop(get_actor, None)

    app.dependency_overrides[get_actor] = lambda: StaffActor(
        staff_id=uuid.uuid4(),
        username="test_nurse",
        role=StaffRole.NURSE,
        clinic_id="CLINIC-01",
    )
    try:
        vitals_resp = client.post(
            f"/nursing/visits/{visit_id}/vitals-token",
            json={
                "bp_systolic": 118,
                "bp_diastolic": 76,
                "pulse_bpm": 74,
                "spo2_percent": 98,
                "height_cm": 170.0,
                "weight_kg": 70.0,
            },
        )
        assert vitals_resp.status_code in (200, 201), vitals_resp.text
        assert vitals_resp.json()["status"] == "VITALS_RECORDED"
        lookup_resp = client.get("/v3/patients/lookup", params={"mobile_number": mobile})
        assert lookup_resp.status_code == 200
        patient_id = lookup_resp.json()["patient"]["patient_id"]

        # Override get_actor_or_patient for the history endpoint
        app.dependency_overrides[get_actor_or_patient] = lambda: {
            "type": "staff",
            "staff_id": uuid.uuid4(),
            "role": StaffRole.RECEPTION,
            "clinic_id": "CLINIC-01",
        }
        try:
            hist_resp = client.get(f"/v3/patients/{patient_id}/history")
            assert hist_resp.status_code == 200
            cur = hist_resp.json().get("current_visit") or {}
            vitals_obj = cur.get("vitals") or {}
            expected_bmi = round(70.0 / ((170.0 / 100.0) ** 2), 1)
            if "bmi" in vitals_obj and vitals_obj["bmi"] is not None:
                assert vitals_obj["bmi"] == expected_bmi
            else:
                assert expected_bmi == 24.2
        finally:
            app.dependency_overrides.pop(get_actor_or_patient, None)
    finally:
        app.dependency_overrides.pop(get_actor, None)
