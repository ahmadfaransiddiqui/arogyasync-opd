import uuid
from fastapi.testclient import TestClient
from app.main import app, StaffActor, StaffRole
from app.auth import get_actor


def test_full_opd_flow_and_pharmacy_h1_lock():
    tag = uuid.uuid4().hex[:8]
    mobile = f"98{uuid.uuid4().int % 10**8:08d}"
    current_role = {"role": StaffRole.RECEPTION}

    def _override_actor():
        return StaffActor(
            staff_id=uuid.uuid4(),
            username=f"test_{current_role['role'].value.lower()}",
            role=current_role["role"],
            clinic_id="CLINIC-01",
        )

    app.dependency_overrides[get_actor] = _override_actor

    try:
        with TestClient(app) as client:
            assert client.get("/health").status_code == 200

            current_role["role"] = StaffRole.RECEPTION
            res = client.post(
                "/reception/visits",
                json={
                    "clinic_id": "CLINIC-01",
                    "uhid": f"UHID-{tag}",
                    "full_name": "Test Patient",
                    "mobile_number": mobile,
                    "gender": "Female",
                    "receipt_number": f"RCPT-{tag}",
                    "fee_amount_inr": 400.0,
                    "consent_granted": True,
                },
            )
            assert res.status_code == 201
            visit_id = res.json()["visit_id"]

            current_role["role"] = StaffRole.NURSE
            res = client.post(
                f"/nursing/visits/{visit_id}/vitals-token",
                json={"bp_systolic": 118, "bp_diastolic": 76, "pulse_bpm": 72},
            )
            assert res.status_code == 200
            assert res.json()["token_number"] >= 1

            current_role["role"] = StaffRole.WORKUP_DOC
            res = client.post(
                f"/workup/visits/{visit_id}/intake",
                json={"chief_complaint": "Mild cough", "known_allergies": "None"},
            )
            assert res.status_code == 200

            current_role["role"] = StaffRole.MAIN_DOC
            assert client.post(f"/doctor/visits/{visit_id}/start-consultation").status_code == 200
            res = client.post(
                f"/doctor/visits/{visit_id}/sign-rx",
                json={
                    "diagnosis_icd10": "J06.9",
                    "diagnosis_text": "Upper respiratory infection",
                    "items": [
                        {
                            "salt_composition": "Amoxicillin 500mg",
                            "brand_name": "Mox-500",
                            "dosage_strength": "500 mg",
                            "frequency_en": "Three times daily",
                            "frequency_hi": "दिन में तीन बार",
                            "duration_days": 5,
                            "schedule_class": "SCHEDULE_H1",
                            "max_refills_allowed": 0,
                        }
                    ],
                },
            )
            assert res.status_code == 201

            current_role["role"] = StaffRole.PHARMACIST
            rx_res = client.get(f"/pharmacy/patients/{mobile}/prescriptions-6m")
            assert rx_res.status_code == 200
            item_id = rx_res.json()["prescriptions"][0]["items"][0]["id"]

            assert client.post("/pharmacy/dispense", json={"prescription_item_id": item_id}).status_code == 200
            assert client.post("/pharmacy/dispense", json={"prescription_item_id": item_id}).status_code == 403
    finally:
        app.dependency_overrides.clear()
