import uuid
from fastapi.testclient import TestClient
from app.main import app, StaffActor, StaffRole
from app.auth import get_actor


def _install_role_override():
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


def test_bilingual_fhir_and_basket_comparator():
    tag = uuid.uuid4().hex[:8]
    mobile = f"98{uuid.uuid4().int % 10**8:08d}"
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            current_role["role"] = StaffRole.RECEPTION
            res = client.post(
                "/reception/visits",
                json={
                    "clinic_id": "CLINIC-01",
                    "uhid": f"UHID-{tag}",
                    "full_name": "Bilingual Test Patient",
                    "mobile_number": mobile,
                    "gender": "Male",
                    "receipt_number": f"RCPT-{tag}",
                    "fee_amount_inr": 500.0,
                    "consent_granted": True,
                },
            )
            assert res.status_code == 201
            visit_id = res.json()["visit_id"]

            current_role["role"] = StaffRole.NURSE
            assert client.post(
                f"/nursing/visits/{visit_id}/vitals-token",
                json={"bp_systolic": 120, "bp_diastolic": 80, "pulse_bpm": 74},
            ).status_code == 200

            current_role["role"] = StaffRole.WORKUP_DOC
            assert client.post(
                f"/workup/visits/{visit_id}/intake",
                json={"chief_complaint": "Fever", "known_allergies": "None"},
            ).status_code == 200

            current_role["role"] = StaffRole.MAIN_DOC
            assert client.post(
                f"/doctor/visits/{visit_id}/start-consultation",
            ).status_code == 200

            sign_res = client.post(
                f"/doctor/visits/{visit_id}/sign-rx",
                json={
                    "diagnosis_icd10": "R50.9",
                    "diagnosis_text": "Fever unspecified",
                    "items": [
                        {
                            "salt_composition": "Paracetamol 500mg",
                            "brand_name": "Dolo-500",
                            "dosage_strength": "500 mg",
                            "frequency_en": "Twice daily",
                            "frequency_hi": "दिन में दो बार",
                            "duration_days": 3,
                            "schedule_class": "OTC",
                            "max_refills_allowed": 1,
                        }
                    ],
                },
            )
            assert sign_res.status_code == 201
            rx_id = sign_res.json()["prescription_id"]

            current_role["role"] = StaffRole.PHARMACIST
            fhir_res = client.get(f"/prescriptions/{rx_id}/bilingual-fhir")
            assert fhir_res.status_code == 200
            assert len(fhir_res.json()) > 0
    finally:
        app.dependency_overrides.clear()


def test_saved_prescription_basket_compare():
    tag = uuid.uuid4().hex[:8]
    mobile = f"99{uuid.uuid4().int % 10**8:08d}"
    current_role = _install_role_override()

    try:
        with TestClient(app) as client:
            current_role["role"] = StaffRole.RECEPTION
            res = client.post(
                "/reception/visits",
                json={
                    "clinic_id": "CLINIC-01",
                    "uhid": f"UHID-{tag}",
                    "full_name": "Basket Rx Patient",
                    "mobile_number": mobile,
                    "gender": "Female",
                    "receipt_number": f"RCPT-{tag}",
                    "fee_amount_inr": 500.0,
                    "consent_granted": True,
                },
            )
            assert res.status_code == 201
            visit_id = res.json()["visit_id"]

            current_role["role"] = StaffRole.NURSE
            assert client.post(
                f"/nursing/visits/{visit_id}/vitals-token",
                json={"bp_systolic": 118, "bp_diastolic": 76, "pulse_bpm": 72},
            ).status_code == 200

            current_role["role"] = StaffRole.WORKUP_DOC
            assert client.post(
                f"/workup/visits/{visit_id}/intake",
                json={"chief_complaint": "Fever", "known_allergies": "None"},
            ).status_code == 200

            current_role["role"] = StaffRole.MAIN_DOC
            assert client.post(
                f"/doctor/visits/{visit_id}/start-consultation",
            ).status_code == 200

            sign_res = client.post(
                f"/doctor/visits/{visit_id}/sign-rx",
                json={
                    "diagnosis_icd10": "R50.9",
                    "diagnosis_text": "Fever unspecified",
                    "items": [
                        {
                            "salt_composition": "Paracetamol 500mg",
                            "brand_name": "Dolo-500",
                            "dosage_strength": "500 mg",
                            "frequency_en": "Twice daily",
                            "frequency_hi": "दिन में दो बार",
                            "duration_days": 3,
                            "schedule_class": "OTC",
                            "max_refills_allowed": 1,
                        }
                    ],
                },
            )
            assert sign_res.status_code == 201
            rx_id = sign_res.json()["prescription_id"]

            current_role["role"] = StaffRole.PHARMACIST
            cmp_res = client.get(f"/prescriptions/{rx_id}/basket-compare")
            assert cmp_res.status_code == 200
            assert cmp_res.json()["prescription_id"] == rx_id
    finally:
        app.dependency_overrides.clear()
