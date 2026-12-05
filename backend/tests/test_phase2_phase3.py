import uuid
from fastapi.testclient import TestClient
from app.main import app


def test_bilingual_fhir_and_basket_comparator():
    tag = uuid.uuid4().hex[:8]
    mobile = f"98{uuid.uuid4().int % 10**8:08d}"

    with TestClient(app) as client:
        # 1. Create visit -> vitals -> work-up -> start consult -> sign Rx
        res = client.post(
            "/reception/visits",
            headers={"X-Staff-Role": "RECEPTION"},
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

        assert client.post(
            f"/nursing/visits/{visit_id}/vitals-token",
            headers={"X-Staff-Role": "NURSE"},
            json={"bp_systolic": 120, "bp_diastolic": 80, "pulse_bpm": 74},
        ).status_code == 200

        assert client.post(
            f"/workup/visits/{visit_id}/intake",
            headers={"X-Staff-Role": "WORKUP_DOC"},
            json={"chief_complaint": "Fever", "known_allergies": "None"},
        ).status_code == 200

        assert client.post(
            f"/doctor/visits/{visit_id}/start-consultation",
            headers={"X-Staff-Role": "MAIN_DOC"},
        ).status_code == 200

        rx_res = client.post(
            f"/doctor/visits/{visit_id}/sign-rx",
            headers={"X-Staff-Role": "MAIN_DOC"},
            json={
                "diagnosis_icd10": "R50.9",
                "diagnosis_text": "Fever, unspecified",
                "items": [
                    {
                        "salt_composition": "Paracetamol",
                        "brand_name": "Generic PCM",
                        "dosage_strength": "650 mg",
                        "frequency_en": "SOS for fever",
                        "frequency_hi": "बुखार होने पर एक गोली",
                        "duration_days": 5,
                        "schedule_class": "OTC",
                        "max_refills_allowed": 2,
                    }
                ],
            },
        )
        assert rx_res.status_code == 201
        rx_id = rx_res.json()["prescription_id"]

        # 2. Verify bilingual Rx + FHIR R4 bundle endpoint
        bilingual_res = client.get(
            f"/prescriptions/{rx_id}/bilingual-fhir",
            headers={"X-Staff-Role": "MAIN_DOC"},
        )
        assert bilingual_res.status_code == 200
        bilingual_body = bilingual_res.json()
        assert bilingual_body["fhir_r4_bundle"]["resourceType"] == "Bundle"
        assert len(bilingual_body["bilingual_items"]) == 1

        # 3. Verify salt-level basket comparator endpoint
        basket_res = client.post(
            "/pharmacy/basket-compare",
            headers={"X-Staff-Role": "PHARMACIST"},
            json={
                "items": [
                    {
                        "salt_composition": "Paracetamol",
                        "dosage_strength": "650 mg",
                        "quantity_units": 15,
                    }
                ]
            },
        )
        assert basket_res.status_code == 200
        basket_body = basket_res.json()
        assert basket_body["currency"] == "INR"
        assert basket_body["lowest_basket_total_inr"] > 0
        assert basket_body["total_potential_savings_inr"] >= 0


def test_saved_prescription_basket_compare():
    tag = uuid.uuid4().hex[:8]
    mobile = f"99{uuid.uuid4().int % 10**8:08d}"

    with TestClient(app) as client:
        res = client.post(
            "/reception/visits",
            headers={"X-Staff-Role": "RECEPTION"},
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

        assert client.post(
            f"/nursing/visits/{visit_id}/vitals-token",
            headers={"X-Staff-Role": "NURSE"},
            json={"bp_systolic": 118, "bp_diastolic": 76, "pulse_bpm": 72},
        ).status_code == 200

        assert client.post(
            f"/workup/visits/{visit_id}/intake",
            headers={"X-Staff-Role": "WORKUP_DOC"},
            json={"chief_complaint": "Fever", "known_allergies": "None"},
        ).status_code == 200

        assert client.post(
            f"/doctor/visits/{visit_id}/start-consultation",
            headers={"X-Staff-Role": "MAIN_DOC"},
        ).status_code == 200

        rx_res = client.post(
            f"/doctor/visits/{visit_id}/sign-rx",
            headers={"X-Staff-Role": "MAIN_DOC"},
            json={
                "diagnosis_icd10": "R50.9",
                "diagnosis_text": "Fever, unspecified",
                "items": [
                    {
                        "salt_composition": "Paracetamol",
                        "brand_name": "Generic PCM",
                        "dosage_strength": "650 mg",
                        "frequency_en": "SOS for fever",
                        "frequency_hi": "बुखार होने पर एक गोली",
                        "duration_days": 5,
                        "schedule_class": "OTC",
                        "max_refills_allowed": 2,
                    }
                ],
            },
        )
        assert rx_res.status_code == 201
        rx_id = rx_res.json()["prescription_id"]

        comp_res = client.get(
            f"/prescriptions/{rx_id}/basket-compare",
            headers={"X-Staff-Role": "PHARMACIST"},
        )
        assert comp_res.status_code == 200
        body = comp_res.json()
        assert body["prescription_id"] == rx_id
        assert body["currency"] == "INR"
        assert len(body["items"]) == 1
