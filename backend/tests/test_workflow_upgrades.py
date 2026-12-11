"""
Workflow & Security Upgrades Tests
Tests for:
1. Receipt credential generation (portal_login_id, portal_passcode_hash)
2. Patient portal login with credentials
3. Custom-quantity pharmacist dispensing
"""
import uuid
from fastapi.testclient import TestClient
from app.main import app, StaffActor, StaffRole
from app.auth import get_actor
from passlib.context import CryptContext


def _install_role_override():
    """Helper to override auth dependency for testing. Returns a mutable dict to switch roles."""
    current_role = {"role": StaffRole.RECEPTION}

    def _override_actor():
        return StaffActor(
            staff_id=uuid.uuid4(),
            username=f"test_{current_role['role'].value.lower()}",
            role=current_role["role"],
            clinic_id="CLINIC-01",
        )

    app.dependency_overrides[get_actor] = _override_actor
    return current_role


def _clear_overrides():
    app.dependency_overrides.clear()


pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def _unique_uhid(prefix: str = "UHID") -> str:
    """Generate unique UHID for test isolation."""
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


def _unique_mobile() -> str:
    """Generate unique mobile number for test isolation."""
    return f"9{uuid.uuid4().int % 10**9:09d}"


def _create_patient(client: TestClient, current_role, uhid: str | None = None, mobile: str | None = None,
                   full_name: str = "Test Patient", gender: str = "Male", fee_amount_inr: float = 500.0, **extra):
    """Create a patient and return the response data."""
    current_role["role"] = StaffRole.RECEPTION
    payload = {
        "clinic_id": "CLINIC-01",
        "uhid": uhid or _unique_uhid(),
        "full_name": full_name,
        "mobile_number": mobile or _unique_mobile(),
        "gender": gender,
        "fee_amount_inr": fee_amount_inr,
        "consent_granted": True,
    }
    payload.update(extra)
    res = client.post("/reception/visits", json=payload)
    return res


def _progress_to_prescription(client: TestClient, current_role, visit_id: str, duration_days: int = 5):
    """Progress a visit through nurse -> workup -> doctor -> signed prescription. Returns prescription_item_id."""
    # Nurse vitals
    current_role["role"] = StaffRole.NURSE
    client.post(f"/nursing/visits/{visit_id}/vitals-token", json={
        "bp_systolic": 120, "bp_diastolic": 80, "pulse_bpm": 72,
        "spo2_percent": 98, "temp_fahrenheit": 98.6,
        "height_cm": 170, "weight_kg": 70
    })

    # Workup
    current_role["role"] = StaffRole.WORKUP_DOC
    client.post(f"/workup/visits/{visit_id}/intake", json={
        "chief_complaint": "Test", "workup_notes": "Test", "known_allergies": "None",
        "mark_ready_for_doctor": True
    })

    # Doctor consultation and prescription
    current_role["role"] = StaffRole.MAIN_DOC
    client.post(f"/doctor/visits/{visit_id}/start-consultation")
    rx_payload = {
        "diagnosis_icd10": "J00",
        "diagnosis_text": "Common cold",
        "items": [{
            "salt_composition": "Paracetamol",
            "brand_name": "Dolo-650",
            "dosage_strength": "650 mg",
            "frequency_en": "Twice daily",
            "frequency_hi": "दिन में दो बार",
            "duration_days": duration_days,
            "schedule_class": "OTC",
            "max_refills_allowed": 0,
        }]
    }
    sign_res = client.post(f"/doctor/visits/{visit_id}/sign-rx", json=rx_payload)
    assert sign_res.status_code == 201, f"Sign prescription failed: {sign_res.text}"
    rx_id = sign_res.json()["prescription_id"]

    # Get prescription item ID from the new endpoint
    current_role["role"] = StaffRole.PHARMACIST
    items_res = client.get(f"/prescriptions/{rx_id}/items")
    assert items_res.status_code == 200, f"Get prescription items failed: {items_res.text}"
    items_data = items_res.json()
    if items_data.get("items"):
        return uuid.UUID(items_data["items"][0]["id"])
    return None


def test_receipt_creates_portal_credentials():
    """Test that receipt creation generates portal login ID and passcode for new patients."""
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            # Create a new patient via receipt with unique identifiers
            payload = {
                "clinic_id": "CLINIC-01",
                "uhid": _unique_uhid("TEST"),
                "full_name": "Test Patient",
                "mobile_number": _unique_mobile(),
                "gender": "Male",
                "fee_amount_inr": 500,
                "consent_granted": True,
            }
            res = client.post("/reception/visits", json=payload)
            assert res.status_code == 201, f"Failed: {res.text}"
            data = res.json()

            # Check response includes portal credentials
            assert "visit_id" in data
            assert "receipt_number" in data
            assert "status" in data
            assert "portal_login_id" in data, "Missing portal_login_id in response"
            assert "portal_passcode" in data, "Missing portal_passcode in response"

            # Validate portal_login_id format
            login_id = data["portal_login_id"]
            assert login_id.startswith("PT-"), f"Unexpected login_id format: {login_id}"

            # Validate passcode is 6 digits
            passcode = data["portal_passcode"]
            assert len(passcode) == 6, f"Passcode should be 6 digits: {passcode}"
            assert passcode.isdigit(), f"Passcode should be numeric: {passcode}"

            # Verify patient has portal_passcode_hash stored (not plaintext)
            # We can't directly check DB here, but we can verify login works
            login_res = client.post("/v3/patient-portal/login", json={
                "login_id": login_id,
                "passcode": passcode,
            })
            assert login_res.status_code == 200, f"Login failed: {login_res.text}"
            login_data = login_res.json()
            assert "access_token" in login_data
            assert login_data["token_type"] == "bearer"
            assert login_data["patient_name"] == "Test Patient"
    finally:
        _clear_overrides()


def test_receipt_existing_patient_preserves_credentials():
    """Test that existing patients keep their portal credentials."""
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            # Create first receipt (generates credentials) with unique identifiers
            uhid = _unique_uhid("EXIST")
            mobile = _unique_mobile()

            payload1 = {
                "clinic_id": "CLINIC-01",
                "uhid": uhid,
                "full_name": "Existing Patient",
                "mobile_number": mobile,
                "gender": "Female",
                "fee_amount_inr": 500,
                "consent_granted": True,
            }
            res1 = client.post("/reception/visits", json=payload1)
            assert res1.status_code == 201
            data1 = res1.json()
            login_id_1 = data1["portal_login_id"]
            passcode_1 = data1["portal_passcode"]

            # Create second receipt for same patient (using same UHID/mobile)
            payload2 = {
                "clinic_id": "CLINIC-01",
                "uhid": uhid,
                "full_name": "Existing Patient Updated",
                "mobile_number": mobile,
                "gender": "Female",
                "fee_amount_inr": 500,
                "consent_granted": True,
            }
            res2 = client.post("/reception/visits", json=payload2)
            assert res2.status_code == 201
            data2 = res2.json()

            # Should return same login_id (credentials not regenerated)
            # Note: passcode is NOT returned for existing patients (security)
            assert data2["portal_login_id"] == login_id_1
            assert "portal_passcode" not in data2 or data2.get("portal_passcode") is None

            # Original credentials should still work
            login_res = client.post("/v3/patient-portal/login", json={
                "login_id": login_id_1,
                "passcode": passcode_1,
            })
            assert login_res.status_code == 200
    finally:
        _clear_overrides()


def test_patient_portal_login_with_login_id():
    """Test patient portal login using portal_login_id."""
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            # Create patient with unique identifiers
            payload = {
                "clinic_id": "CLINIC-01",
                "uhid": _unique_uhid("LOGIN"),
                "full_name": "Login Test Patient",
                "mobile_number": _unique_mobile(),
                "gender": "Male",
                "fee_amount_inr": 500,
                "consent_granted": True,
            }
            res = client.post("/reception/visits", json=payload)
            assert res.status_code == 201
            data = res.json()
            login_id = data["portal_login_id"]
            passcode = data["portal_passcode"]

            # Login with portal_login_id
            login_res = client.post("/v3/patient-portal/login", json={
                "login_id": login_id,
                "passcode": passcode,
            })
            assert login_res.status_code == 200
            login_data = login_res.json()
            assert "access_token" in login_data
            assert login_data["patient_name"] == "Login Test Patient"
    finally:
        _clear_overrides()


def test_patient_portal_login_with_uhid():
    """Test patient portal login using UHID as login_id."""
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            # Create patient with unique identifiers
            uhid = _unique_uhid("UHIDLOGIN")
            payload = {
                "clinic_id": "CLINIC-01",
                "uhid": uhid,
                "full_name": "UHID Login Patient",
                "mobile_number": _unique_mobile(),
                "gender": "Female",
                "fee_amount_inr": 500,
                "consent_granted": True,
            }
            res = client.post("/reception/visits", json=payload)
            assert res.status_code == 201
            data = res.json()
            passcode = data["portal_passcode"]

            # Login with UHID
            login_res = client.post("/v3/patient-portal/login", json={
                "login_id": uhid,
                "passcode": passcode,
            })
            assert login_res.status_code == 200
            login_data = login_res.json()
            assert login_data["patient_name"] == "UHID Login Patient"
    finally:
        _clear_overrides()


def test_patient_portal_login_invalid_passcode():
    """Test login fails with wrong passcode."""
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            # Create patient with unique identifiers
            payload = {
                "clinic_id": "CLINIC-01",
                "uhid": _unique_uhid("INVALID"),
                "full_name": "Invalid Passcode Patient",
                "mobile_number": _unique_mobile(),
                "gender": "Male",
                "fee_amount_inr": 500,
                "consent_granted": True,
            }
            res = client.post("/reception/visits", json=payload)
            assert res.status_code == 201
            data = res.json()
            login_id = data["portal_login_id"]

            # Login with wrong passcode
            login_res = client.post("/v3/patient-portal/login", json={
                "login_id": login_id,
                "passcode": "000000",
            })
            assert login_res.status_code == 401
            assert "Invalid login ID or passcode" in login_res.json()["detail"]
    finally:
        _clear_overrides()


def test_patient_portal_login_nonexistent_patient():
    """Test login fails for non-existent patient."""
    login_res = TestClient(app).post("/v3/patient-portal/login", json={
        "login_id": "PT-NONEXISTENT",
        "passcode": "123456",
    })
    assert login_res.status_code == 401


def test_patient_portal_login_no_credentials():
    """Test login fails for patient without portal credentials."""
    # This would require creating a patient directly in DB without credentials
    # For now, test that login_id without passcode fails
    login_res = TestClient(app).post("/v3/patient-portal/login", json={
        "login_id": "PT-NOPASS",
        "passcode": "",
    })
    assert login_res.status_code == 422  # Validation error (min_length=6)


def test_custom_dispense_valid_quantity():
    """Test pharmacist custom-quantity dispense with valid quantity."""
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            # First create a patient and prescription
            res = _create_patient(client, current_role)
            assert res.status_code == 201
            visit_id = res.json()["visit_id"]

            # Progress to prescription
            item_id = _progress_to_prescription(client, current_role, visit_id, duration_days=5)
            assert item_id is not None, "Failed to get prescription item ID"

            # Now test custom dispense as pharmacist
            current_role["role"] = StaffRole.PHARMACIST

            # Custom dispense 2 units (out of 10 total = 5 days * 2/day)
            dispense_res = client.post("/pharmacist/dispense-custom", json={
                "prescription_item_id": str(item_id),
                "custom_quantity": 2,
                "notes": "Patient requested 2 tablets",
            })
            assert dispense_res.status_code == 200, f"Failed: {dispense_res.text}"
            dispense_data = dispense_res.json()
            assert dispense_data["custom_quantity"] == 2
            assert dispense_data["dispensed_count"] == 2
            assert dispense_data["remaining"] == 8  # 10 - 2
            assert dispense_data["notes"] == "Patient requested 2 tablets"
    finally:
        _clear_overrides()


def test_custom_dispense_exceeds_remaining():
    """Test custom-quantity dispense fails when exceeding remaining."""
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            # Create patient and prescription
            res = _create_patient(client, current_role)
            assert res.status_code == 201
            visit_id = res.json()["visit_id"]

            item_id = _progress_to_prescription(client, current_role, visit_id, duration_days=3)
            assert item_id is not None, "Failed to get prescription item ID"

            current_role["role"] = StaffRole.PHARMACIST

            # Total required = 3 days * 2/day = 6
            # Try to dispense 10 (exceeds remaining)
            dispense_res = client.post("/pharmacist/dispense-custom", json={
                "prescription_item_id": str(item_id),
                "custom_quantity": 10,
            })
            assert dispense_res.status_code == 400
            error_data = dispense_res.json()
            assert "exceeds remaining" in error_data["detail"]["error"].lower()
            assert error_data["detail"]["remaining"] == 6
    finally:
        _clear_overrides()


def test_custom_dispense_zero_quantity():
    """Test custom-quantity dispense fails with zero/negative quantity."""
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            # Create minimal setup
            res = _create_patient(client, current_role)
            assert res.status_code == 201
            visit_id = res.json()["visit_id"]

            item_id = _progress_to_prescription(client, current_role, visit_id, duration_days=5)
            assert item_id is not None, "Failed to get prescription item ID"

            current_role["role"] = StaffRole.PHARMACIST

            # Try zero quantity (Pydantic validation rejects with 422)
            dispense_res = client.post("/pharmacist/dispense-custom", json={
                "prescription_item_id": str(item_id),
                "custom_quantity": 0,
            })
            assert dispense_res.status_code == 422

            # Try negative quantity (Pydantic validation rejects with 422)
            dispense_res2 = client.post("/pharmacist/dispense-custom", json={
                "prescription_item_id": str(item_id),
                "custom_quantity": -5,
            })
            assert dispense_res2.status_code == 422
    finally:
        _clear_overrides()


def test_patient_access_own_history_only():
    """Test that patients can only access their own history via JWT."""
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            # Create two patients with unique identifiers
            payload1 = {
                "clinic_id": "CLINIC-01",
                "uhid": _unique_uhid("ACC1"),
                "full_name": "Patient One",
                "mobile_number": _unique_mobile(),
                "gender": "Male",
                "fee_amount_inr": 500,
                "consent_granted": True,
            }
            res1 = client.post("/reception/visits", json=payload1)
            assert res1.status_code == 201
            passcode_1 = res1.json()["portal_passcode"]

            payload2 = {
                "clinic_id": "CLINIC-01",
                "uhid": _unique_uhid("ACC2"),
                "full_name": "Patient Two",
                "mobile_number": _unique_mobile(),
                "gender": "Female",
                "fee_amount_inr": 500,
                "consent_granted": True,
            }
            res2 = client.post("/reception/visits", json=payload2)
            assert res2.status_code == 201
            passcode_2 = res2.json()["portal_passcode"]

            # Login as Patient One
            login1 = client.post("/v3/patient-portal/login", json={
                "login_id": payload1["uhid"],
                "passcode": passcode_1,
            })
            assert login1.status_code == 200
            token1 = login1.json()["access_token"]

            # Login as Patient Two
            login2 = client.post("/v3/patient-portal/login", json={
                "login_id": payload2["uhid"],
                "passcode": passcode_2,
            })
            assert login2.status_code == 200
            token2 = login2.json()["access_token"]

            # Get patient IDs from login response
            patient_id_1 = login1.json()["patient_id"]
            patient_id_2 = login2.json()["patient_id"]

            # Patient One tries to access Patient Two's history - should fail
            headers1 = {"Authorization": f"Bearer {token1}"}
            res = client.get(f"/v3/patients/{patient_id_2}/history-full", headers=headers1)
            assert res.status_code == 403

            # Patient One accesses own history - should succeed
            res = client.get(f"/v3/patients/{patient_id_1}/history-full", headers=headers1)
            assert res.status_code == 200
    finally:
        _clear_overrides()


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])