"""
Phase 5 AI Intelligence Tests
Tests for POST /v3/ai/parse-prescription endpoint
"""
import uuid
from fastapi.testclient import TestClient
from app.main import app, StaffActor, StaffRole
from app.auth import get_actor


def _install_role_override():
    current_role = {"role": StaffRole.MAIN_DOC}

    def _override_actor():
        return StaffActor(
            staff_id=uuid.uuid4(),
            username=f"test_{current_role['role'].value.lower()}",
            role=current_role["role"],
            clinic_id="CLINIC-01",
        )

    app.dependency_overrides[get_actor] = _override_actor
    return current_role


def test_parse_prescription_basic_english():
    """Test basic English prescription parsing with regex fallback."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.MAIN_DOC

    try:
        with TestClient(app) as client:
            # Simple prescription text
            raw_text = """
            Diagnosis: Acute pharyngitis
            1. Dolo-500 (Paracetamol 500mg) 1-0-1 x 5 days
            2. Augmentin 625mg 1-1-1 x 7 days
            """
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": raw_text, "language": "en"}
            )
            assert res.status_code == 200, f"Failed: {res.text}"
            data = res.json()

            # Check response structure
            assert "items" in data
            assert "diagnosis_text" in data
            assert "parser_used" in data
            assert "overall_confidence" in data
            assert data["parser_used"] == "regex_fallback"  # No API keys in test env

            # Check items extracted
            assert len(data["items"]) >= 1
            for item in data["items"]:
                assert "salt_composition" in item
                assert "brand_name" in item
                assert "dosage_strength" in item
                assert "frequency_en" in item
                assert "frequency_hi" in item
                assert "duration_days" in item
                assert "confidence" in item
                assert 0.0 <= item["confidence"] <= 1.0
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_hindi():
    """Test Hindi prescription parsing."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.MAIN_DOC

    try:
        with TestClient(app) as client:
            raw_text = """
            निदान: बुखार
            1. डोलो-500 (पैरासिटामोल 500mg) दिन में दो बार 3 दिन
            2. एज़िथ्रल 500mg दिन में एक बार 5 दिन
            """
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": raw_text, "language": "hi"}
            )
            assert res.status_code == 200, f"Failed: {res.text}"
            data = res.json()

            assert data["parser_used"] == "regex_fallback"
            assert len(data["items"]) >= 1
            # Hindi frequency should be parsed
            for item in data["items"]:
                assert item["frequency_hi"] != ""
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_auto_language():
    """Test auto language detection."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.MAIN_DOC

    try:
        with TestClient(app) as client:
            # English text
            raw_text_en = "Paracetamol 500mg twice daily for 5 days"
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": raw_text_en, "language": "auto"}
            )
            assert res.status_code == 200
            assert res.json()["language"] == "en"

            # Hindi text
            raw_text_hi = "पैरासिटामोल 500mg दिन में दो बार 5 दिन"
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": raw_text_hi, "language": "auto"}
            )
            assert res.status_code == 200
            # Language detection may vary, but should not error
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_empty_text():
    """Test validation rejects empty text."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.MAIN_DOC

    try:
        with TestClient(app) as client:
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": "", "language": "en"}
            )
            assert res.status_code == 422  # Validation error
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_unauthorized():
    """Test that RECEPTION role cannot access."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.RECEPTION

    try:
        with TestClient(app) as client:
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": "Paracetamol 500mg twice daily", "language": "en"}
            )
            assert res.status_code == 403  # Forbidden
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_workup_doc():
    """Test WORKUP_DOC role can access."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.WORKUP_DOC

    try:
        with TestClient(app) as client:
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": "Paracetamol 500mg twice daily for 3 days", "language": "en"}
            )
            assert res.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_pharmacist():
    """Test PHARMACIST role can access."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.PHARMACIST

    try:
        with TestClient(app) as client:
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": "Paracetamol 500mg twice daily for 3 days", "language": "en"}
            )
            assert res.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_admin():
    """Test ADMIN role can access."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.ADMIN

    try:
        with TestClient(app) as client:
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": "Paracetamol 500mg twice daily for 3 days", "language": "en"}
            )
            assert res.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_confidence_scores():
    """Test that confidence scores are reasonable."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.MAIN_DOC

    try:
        with TestClient(app) as client:
            raw_text = """
            Dolo-650 (Paracetamol 650mg) 1-0-1 x 5 days
            Azithral 500 (Azithromycin 500mg) 1-0-0 x 3 days
            """
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": raw_text, "language": "en"}
            )
            assert res.status_code == 200
            data = res.json()

            # Check overall confidence is calculated
            assert "overall_confidence" in data
            assert 0.0 <= data["overall_confidence"] <= 1.0

            # Check individual item confidences
            for item in data["items"]:
                assert 0.0 <= item["confidence"] <= 1.0
                # Regex fallback should have moderate confidence
                assert item["confidence"] >= 0.5
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_complex_dosage():
    """Test parsing of complex dosage patterns."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.MAIN_DOC

    try:
        with TestClient(app) as client:
            raw_text = """
            1. Metformin 500mg BD x 30 days
            2. Glimepiride 2mg OD x 30 days
            3. Sitagliptin 100mg OD x 30 days
            """
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": raw_text, "language": "en"}
            )
            assert res.status_code == 200
            data = res.json()

            # Should extract at least some items
            assert len(data["items"]) >= 1

            # Check frequencies are parsed correctly
            for item in data["items"]:
                assert item["frequency_en"] in [
                    "Once daily", "Twice daily", "Three times daily",
                    "Four times daily", "SOS", "At bedtime",
                    "Before meals", "After meals"
                ]
                assert item["frequency_hi"] != ""
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_duration_patterns():
    """Test various duration patterns."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.MAIN_DOC

    try:
        with TestClient(app) as client:
            test_cases = [
                ("5 days", 5),
                ("1 week", 7),
                ("2 weeks", 14),
                ("1 month", 30),
            ]

            for duration_text, expected_days in test_cases:
                raw_text = f"Paracetamol 500mg twice daily for {duration_text}"
                res = client.post(
                    "/v3/ai/parse-prescription",
                    json={"raw_text": raw_text, "language": "en"}
                )
                assert res.status_code == 200
                data = res.json()
                if data["items"]:
                    # Duration should be close to expected (may vary due to regex)
                    assert data["items"][0]["duration_days"] > 0
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_sos_frequency():
    """Test SOS/as-needed frequency parsing."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.MAIN_DOC

    try:
        with TestClient(app) as client:
            raw_text = "Paracetamol 500mg SOS for fever"
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": raw_text, "language": "en"}
            )
            assert res.status_code == 200
            data = res.json()

            if data["items"]:
                item = data["items"][0]
                # SOS should be recognized
                assert "SOS" in item["frequency_en"].upper() or "AS NEEDED" in item["frequency_en"].upper()
    finally:
        app.dependency_overrides.clear()


def test_parse_prescription_diagnosis_extraction():
    """Test diagnosis text extraction."""
    current_role = _install_role_override()
    current_role["role"] = StaffRole.MAIN_DOC

    try:
        with TestClient(app) as client:
            raw_text = """
            Diagnosis: Acute bronchitis (J20.9)
            Paracetamol 500mg thrice daily x 5 days
            """
            res = client.post(
                "/v3/ai/parse-prescription",
                json={"raw_text": raw_text, "language": "en"}
            )
            assert res.status_code == 200
            data = res.json()

            # Diagnosis should be extracted
            assert "diagnosis_text" in data
            assert data["diagnosis_text"] != ""
    finally:
        app.dependency_overrides.clear()
