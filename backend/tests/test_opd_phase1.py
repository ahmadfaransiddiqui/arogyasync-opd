import uuid
from fastapi.testclient import TestClient
from app.main import app


def test_full_opd_flow_and_pharmacy_h1_lock():
    tag = uuid.uuid4().hex[:8]
    mobile = f"98{uuid.uuid4().int % 10**8:08d}"

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

        # Reception creates visit
        res = client.post(
            "/reception/visits",
            headers={"X-Staff-Role": "RECEPTION"},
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

        # Nursing records vitals & gets token
        res = client.post(
            f"/nursing/visits/{visit_id}/vitals-token",
            headers={"X-Staff-Role": "NURSE"},
            json={"bp_systolic": 118, "bp_diastolic": 76, "pulse_bpm": 72},
        )
        assert res.status_code == 200
        assert res.json()["token_number"] >= 1

        # Work-up intake
        res = client.post(
            f"/workup/visits/{visit_id}/intake",
            headers={"X-Staff-Role": "WORKUP_DOC"},
            json={"chief_complaint": "Mild cough", "known_allergies": "None"},
        )
        assert res.status_code == 200

        # Main doctor starts consultation & signs Rx with Schedule H1 item
        assert client.post(f"/doctor/visits/{visit_id}/start-consultation", headers={"X-Staff-Role": "MAIN_DOC"}).status_code == 200
        res = client.post(
            f"/doctor/visits/{visit_id}/sign-rx",
            headers={"X-Staff-Role": "MAIN_DOC"},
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

        # Pharmacist lookup, 1st dispense succeeds, 2nd dispense is locked with 403
        rx_res = client.get(f"/pharmacy/patients/{mobile}/prescriptions-6m", headers={"X-Staff-Role": "PHARMACIST"})
        assert rx_res.status_code == 200
        item_id = rx_res.json()["prescriptions"][0]["items"][0]["id"]

        assert client.post("/pharmacy/dispense", headers={"X-Staff-Role": "PHARMACIST"}, json={"prescription_item_id": item_id}).status_code == 200
        assert client.post("/pharmacy/dispense", headers={"X-Staff-Role": "PHARMACIST"}, json={"prescription_item_id": item_id}).status_code == 403
