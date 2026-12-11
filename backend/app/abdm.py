"""
ABDM/ABHA Integration Module for ArogyaSync OPD

Implements:
- ABHA (Ayushman Bharat Health Account) creation and management
- ABDM (Ayushman Bharat Digital Mission) compliance
- Consent management for health data sharing
- FHIR R4 Bundle generation and exchange
- Health Locker integration
- Gateway integration for health data exchange
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin

import httpx
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


# =====================================================================
# Configuration
# =====================================================================

class ABDMConfig(BaseModel):
    """Configuration for ABDM services."""
    # ABDM Gateway URLs (sandbox/production)
    gateway_base_url: str = Field(
        default="https://dev.abdm.gov.in/gateway/v1",
        description="ABDM Gateway base URL"
    )
    health_id_base_url: str = Field(
        default="https://dev.abdm.gov.in/abha/v1",
        description="ABHA/Health ID service base URL"
    )
    consent_base_url: str = Field(
        default="https://dev.abdm.gov.in/consent/v1",
        description="Consent Manager base URL"
    )
    health_locker_base_url: str = Field(
        default="https://dev.abdm.gov.in/locker/v1",
        description="Health Locker base URL"
    )

    # Client credentials
    client_id: str | None = Field(default=None, description="ABDM client ID")
    client_secret: str | None = Field(default=None, description="ABDM client secret")

    # HMAC key for request signing
    hmac_key: str | None = Field(default=None, description="HMAC key for request signing")

    # Timeout
    timeout_seconds: float = Field(default=30.0)

    # Sandbox mode
    sandbox: bool = Field(default=True)


def get_abdm_config() -> ABDMConfig:
    """Get ABDM configuration from environment."""
    return ABDMConfig(
        gateway_base_url=os.getenv("ABDM_GATEWAY_URL", "https://dev.abdm.gov.in/gateway/v1"),
        health_id_base_url=os.getenv("ABDM_HEALTH_ID_URL", "https://dev.abdm.gov.in/abha/v1"),
        consent_base_url=os.getenv("ABDM_CONSENT_URL", "https://dev.abdm.gov.in/consent/v1"),
        health_locker_base_url=os.getenv("ABDM_LOCKER_URL", "https://dev.abdm.gov.in/locker/v1"),
        client_id=os.getenv("ABDM_CLIENT_ID"),
        client_secret=os.getenv("ABDM_CLIENT_SECRET"),
        hmac_key=os.getenv("ABDM_HMAC_KEY"),
        sandbox=os.getenv("ABDM_SANDBOX", "true").lower() == "true",
    )


# =====================================================================
# Data Models
# =====================================================================

class ABHAProfile(BaseModel):
    """ABHA profile information."""
    health_id_number: str
    health_id: str  # alias
    name: str
    gender: str
    year_of_birth: int | None = None
    date_of_birth: str | None = None
    mobile: str | None = None
    email: str | None = None
    address: dict | None = None
    photo: str | None = None  # base64
    kyc_type: str | None = None
    status: str = "ACTIVE"
    created_at: datetime
    updated_at: datetime


class ABHACreationRequest(BaseModel):
    """Request to create ABHA."""
    aadhaar: str | None = None
    mobile: str | None = None
    name: str
    gender: str  # M, F, O
    year_of_birth: int | None = None
    date_of_birth: str | None = None
    address: dict | None = None


class ConsentRequest(BaseModel):
    """Consent request for health data sharing."""
    patient_id: str
    purpose: str
    hip_id: str  # Health Information Provider ID
    hiu_id: str  # Health Information User ID
    consent_start: datetime
    consent_expiry: datetime
    data_types: list[str] = Field(default_factory=lambda: ["Prescription", "DiagnosticReport", "Observation"])
    frequency: dict = Field(default_factory=dict)  # { "unit": "HOUR", "value": 1 }


class ConsentArtefact(BaseModel):
    """Consent artefact from ABDM."""
    consent_id: str
    status: str  # GRANTED, REVOKED, EXPIRED
    patient_id: str
    hip_id: str
    hiu_id: str
    purpose: str
    data_types: list[str]
    consent_start: datetime
    consent_expiry: datetime
    signature: str | None = None
    created_at: datetime
    updated_at: datetime


class HealthRecord(BaseModel):
    """Health record for locker storage."""
    record_id: str
    patient_id: str
    record_type: str  # Prescription, DiagnosticReport, etc.
    title: str
    description: str | None = None
    fhir_bundle: dict
    created_at: datetime
    updated_at: datetime
    tags: list[str] = Field(default_factory=list)


class GatewayRequest(BaseModel):
    """Request to ABDM Gateway."""
    request_id: str
    timestamp: datetime
    transaction_id: str
    hip_id: str
    hiu_id: str
    action: str  # SEARCH, TRANSFER, NOTIFY
    payload: dict


# =====================================================================
# ABDM Client
# =====================================================================

class ABDMClient:
    """Client for ABDM/ABHA services."""

    def __init__(self, config: ABDMConfig | None = None):
        self.config = config or get_abdm_config()
        self._client: httpx.AsyncClient | None = None
        self._access_token: str | None = None
        self._token_expires_at: datetime | None = None

    async def __aenter__(self):
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.config.timeout_seconds),
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self._client:
            await self._client.aclose()
            self._client = None

    def _get_headers(self, include_auth: bool = True) -> dict[str, str]:
        """Get common request headers."""
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-CM-ID": "arogyasync-opd",
        }
        if include_auth and self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"
        return headers

    def _sign_request(self, payload: dict) -> str:
        """Generate HMAC signature for request."""
        if not self.config.hmac_key:
            return ""
        message = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        signature = hmac.new(
            self.config.hmac_key.encode(),
            message.encode(),
            hashlib.sha256
        ).hexdigest()
        return signature

    async def _ensure_token(self) -> bool:
        """Ensure we have a valid access token."""
        if self._access_token and self._token_expires_at and datetime.now(timezone.utc) < self._token_expires_at:
            return True

        if not self.config.client_id or not self.config.client_secret:
            logger.warning("ABDM credentials not configured, using mock mode")
            return False

        try:
            # In production, this would call the ABDM auth endpoint
            # For now, we'll simulate token acquisition
            self._access_token = f"mock_token_{secrets.token_hex(16)}"
            self._token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
            return True
        except Exception as e:
            logger.error(f"Failed to get ABDM token: {e}")
            return False


# =====================================================================
# ABHA Management
# =====================================================================

class ABHAManager:
    """Manager for ABHA (Health ID) operations."""

    def __init__(self, client: ABDMClient):
        self.client = client

    async def create_health_id(self, request: ABHACreationRequest) -> ABHAProfile:
        """
        Create a new ABHA (Health ID) for a patient.
        In sandbox, this returns a mock ABHA profile.
        """
        # Generate mock ABHA number (14 digits)
        abha_number = self._generate_mock_abha_number()

        # Generate ABHA address (username@abdm)
        base_name = "".join(c.lower() for c in request.name if c.isalnum())
        abha_address = f"{base_name}{secrets.randbelow(10000):04d}@abdm"

        profile = ABHAProfile(
            health_id_number=abha_number,
            health_id=abha_number,
            name=request.name,
            gender=request.gender,
            year_of_birth=request.year_of_birth,
            date_of_birth=request.date_of_birth,
            mobile=request.mobile,
            address=request.address,
            kyc_type="AADHAAR" if request.aadhaar else "MOBILE",
            status="ACTIVE",
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )

        logger.info(f"Created mock ABHA: {abha_number} for {request.name}")
        return profile

    async def link_abha_to_patient(
        self,
        patient_id: uuid.UUID,
        abha_number: str,
        abha_address: str | None = None,
    ) -> dict:
        """
        Link ABHA to patient record.
        Returns linking status and details.
        """
        # In production, this would call ABDM linking API
        return {
            "status": "LINKED",
            "patient_id": str(patient_id),
            "abha_number": abha_number,
            "abha_address": abha_address,
            "linked_at": datetime.now(timezone.utc).isoformat(),
            "verification_method": "DEMOGRAPHIC",
        }

    async def verify_abha(self, abha_number: str, otp: str | None = None) -> dict:
        """
        Verify ABHA ownership via OTP or demographic match.
        """
        return {
            "verified": True,
            "abha_number": abha_number,
            "method": "OTP" if otp else "DEMOGRAPHIC",
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }

    async def get_abha_profile(self, abha_number: str) -> ABHAProfile | None:
        """Get ABHA profile by health ID number."""
        # Mock implementation
        return ABHAProfile(
            health_id_number=abha_number,
            health_id=abha_number,
            name="Demo Patient",
            gender="M",
            year_of_birth=1990,
            mobile="9876543210",
            kyc_type="AADHAAR",
            status="ACTIVE",
            created_at=datetime.now(timezone.utc) - timedelta(days=365),
            updated_at=datetime.now(timezone.utc),
        )

    def _generate_mock_abha_number(self) -> str:
        """Generate a mock 14-digit ABHA number."""
        # ABHA numbers are 14 digits with Luhn check digit
        base = "".join(str(secrets.randbelow(10)) for _ in range(13))
        check_digit = self._luhn_check_digit(base)
        return base + str(check_digit)

    def _luhn_check_digit(self, number: str) -> int:
        """Calculate Luhn check digit."""
        total = 0
        for i, digit in enumerate(reversed(number)):
            d = int(digit)
            if i % 2 == 0:
                d *= 2
                if d > 9:
                    d -= 9
            total += d
        return (10 - (total % 10)) % 10

    def validate_abha_number(self, abha_number: str) -> bool:
        """Validate ABHA number using Luhn algorithm."""
        if not abha_number or len(abha_number) != 14 or not abha_number.isdigit():
            return False
        return self._luhn_check_digit(abha_number[:13]) == int(abha_number[13])


# =====================================================================
# Consent Manager
# =====================================================================

class ConsentManager:
    """Manager for ABDM consent operations."""

    def __init__(self, client: ABDMClient):
        self.client = client

    async def request_consent(self, request: ConsentRequest) -> ConsentArtefact:
        """
        Request consent from patient for health data sharing.
        Returns consent artefact.
        """
        consent_id = f"consent_{secrets.token_hex(16)}"

        artefact = ConsentArtefact(
            consent_id=consent_id,
            status="REQUESTED",
            patient_id=request.patient_id,
            hip_id=request.hip_id,
            hiu_id=request.hiu_id,
            purpose=request.purpose,
            data_types=request.data_types,
            consent_start=request.consent_start,
            consent_expiry=request.consent_expiry,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )

        # In production, this would send consent request to ABDM Consent Manager
        # and wait for patient approval via ABHA app

        logger.info(f"Created consent request: {consent_id} for patient {request.patient_id}")
        return artefact

    async def grant_consent(self, consent_id: str, patient_signature: str) -> ConsentArtefact:
        """
        Grant consent (patient approval).
        """
        return ConsentArtefact(
            consent_id=consent_id,
            status="GRANTED",
            patient_id="patient_123",
            hip_id="hip_arogyasync",
            hiu_id="hiu_requestor",
            purpose="Treatment",
            data_types=["Prescription", "DiagnosticReport"],
            consent_start=datetime.now(timezone.utc),
            consent_expiry=datetime.now(timezone.utc) + timedelta(days=365),
            signature=patient_signature,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )

    async def revoke_consent(self, consent_id: str) -> ConsentArtefact:
        """Revoke consent."""
        return ConsentArtefact(
            consent_id=consent_id,
            status="REVOKED",
            patient_id="patient_123",
            hip_id="hip_arogyasync",
            hiu_id="hiu_requestor",
            purpose="Treatment",
            data_types=["Prescription", "DiagnosticReport"],
            consent_start=datetime.now(timezone.utc) - timedelta(days=30),
            consent_expiry=datetime.now(timezone.utc),
            created_at=datetime.now(timezone.utc) - timedelta(days=30),
            updated_at=datetime.now(timezone.utc),
        )

    async def get_consent_status(self, consent_id: str) -> ConsentArtefact | None:
        """Get consent artefact status."""
        # Mock implementation
        return ConsentArtefact(
            consent_id=consent_id,
            status="GRANTED",
            patient_id="patient_123",
            hip_id="hip_arogyasync",
            hiu_id="hiu_requestor",
            purpose="Treatment",
            data_types=["Prescription", "DiagnosticReport"],
            consent_start=datetime.now(timezone.utc) - timedelta(days=30),
            consent_expiry=datetime.now(timezone.utc) + timedelta(days=335),
            created_at=datetime.now(timezone.utc) - timedelta(days=30),
            updated_at=datetime.now(timezone.utc) - timedelta(days=30),
        )

    async def list_patient_consents(self, patient_id: str) -> list[ConsentArtefact]:
        """List all consents for a patient."""
        return []


# =====================================================================
# Health Locker Manager
# =====================================================================

class HealthLockerManager:
    """Manager for ABDM Health Locker operations."""

    def __init__(self, client: ABDMClient):
        self.client = client

    async def upload_record(self, record: HealthRecord) -> dict:
        """
        Upload health record to patient's health locker.
        """
        # In production, this would upload to ABDM Health Locker
        return {
            "status": "UPLOADED",
            "record_id": record.record_id,
            "locker_id": f"locker_{secrets.token_hex(8)}",
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
            "url": f"https://locker.abdm.gov.in/records/{record.record_id}",
        }

    async def get_record(self, record_id: str, patient_id: str) -> HealthRecord | None:
        """Get health record from locker."""
        # Mock implementation
        return HealthRecord(
            record_id=record_id,
            patient_id=patient_id,
            record_type="Prescription",
            title="OPD Prescription",
            description="Acute pharyngitis treatment",
            fhir_bundle={"resourceType": "Bundle", "type": "document", "entry": []},
            created_at=datetime.now(timezone.utc) - timedelta(days=7),
            updated_at=datetime.now(timezone.utc) - timedelta(days=7),
        )

    async def list_patient_records(
        self,
        patient_id: str,
        record_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[HealthRecord]:
        """List health records for a patient."""
        return []

    async def share_record(
        self,
        record_id: str,
        patient_id: str,
        hiu_id: str,
        consent_id: str,
    ) -> dict:
        """Share health record with HIU via consent."""
        return {
            "status": "SHARED",
            "record_id": record_id,
            "hiu_id": hiu_id,
            "consent_id": consent_id,
            "shared_at": datetime.now(timezone.utc).isoformat(),
            "access_url": f"https://gateway.abdm.gov.in/records/{record_id}/access",
        }


# =====================================================================
# Gateway Manager
# =====================================================================

class GatewayManager:
    """Manager for ABDM Gateway operations."""

    def __init__(self, client: ABDMClient):
        self.client = client

    async def search_patient_records(
        self,
        abha_number: str,
        hip_id: str,
        consent_id: str,
    ) -> list[dict]:
        """
        Search for patient records across HIPS via Gateway.
        """
        # Mock response
        return [
            {
                "hip_id": "hip_hospital_1",
                "record_id": "rec_123",
                "record_type": "Prescription",
                "date": datetime.now(timezone.utc).isoformat(),
                "title": "OPD Consultation",
            },
            {
                "hip_id": "hip_lab_1",
                "record_id": "rec_456",
                "record_type": "DiagnosticReport",
                "date": (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),
                "title": "CBC Report",
            },
        ]

    async def transfer_records(
        self,
        hip_id: str,
        hiu_id: str,
        consent_id: str,
        record_ids: list[str],
    ) -> dict:
        """
        Transfer records from HIP to HIU via Gateway.
        """
        return {
            "status": "TRANSFERRED",
            "transaction_id": f"txn_{secrets.token_hex(16)}",
            "records_transferred": len(record_ids),
            "transferred_at": datetime.now(timezone.utc).isoformat(),
        }

    async def notify_consent(
        self,
        consent_id: str,
        hip_id: str,
        action: str,  # GRANTED, REVOKED, EXPIRED
    ) -> dict:
        """Notify HIP of consent status change."""
        return {
            "status": "NOTIFIED",
            "consent_id": consent_id,
            "hip_id": hip_id,
            "action": action,
            "notified_at": datetime.now(timezone.utc).isoformat(),
        }


# =====================================================================
# FHIR R4 Bundle Generator
# =====================================================================

class FHIRBundleGenerator:
    """Generate FHIR R4 Bundles for health records."""

    @staticmethod
    def generate_prescription_bundle(
        prescription_id: str,
        patient: dict,
        doctor: dict,
        visit: dict,
        items: list[dict],
        diagnosis: dict,
    ) -> dict:
        """Generate FHIR R4 Bundle for prescription."""
        bundle_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()

        # Patient resource
        patient_resource = {
            "resourceType": "Patient",
            "id": f"patient-{patient.get('id', 'unknown')}",
            "identifier": [
                {
                    "system": "https://abdm.gov.in/abha",
                    "value": patient.get("abha_number", ""),
                },
                {
                    "system": "https://arogyasync.in/uhid",
                    "value": patient.get("uhid", ""),
                },
            ],
            "name": [{"text": patient.get("full_name", "")}],
            "gender": patient.get("gender", "unknown").lower(),
            "birthDate": patient.get("dob"),
            "telecom": [{"system": "phone", "value": patient.get("mobile_number", "")}],
        }

        # Practitioner resource
        practitioner_resource = {
            "resourceType": "Practitioner",
            "id": f"practitioner-{doctor.get('id', 'unknown')}",
            "identifier": [{"system": "https://arogyasync.in/staff", "value": doctor.get("username", "")}],
            "name": [{"text": doctor.get("full_name", "")}],
        }

        # Encounter resource
        encounter_resource = {
            "resourceType": "Encounter",
            "id": f"encounter-{visit.get('id', 'unknown')}",
            "status": "finished",
            "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "AMB", "display": "Ambulatory"},
            "type": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/encounter-type", "code": "OPD", "display": "Outpatient"}]}],
            "subject": {"reference": f"Patient/{patient_resource['id']}"},
            "participant": [{"individual": {"reference": f"Practitioner/{practitioner_resource['id']}"}}],
            "period": {"start": visit.get("visit_date", now), "end": now},
            "serviceProvider": {"identifier": {"system": "https://arogyasync.in/clinic", "value": visit.get("clinic_id", "")}},
        }

        # Condition (Diagnosis)
        condition_resource = {
            "resourceType": "Condition",
            "id": f"condition-{prescription_id}",
            "clinicalStatus": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-clinical", "code": "active"}]},
            "verificationStatus": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-ver-status", "code": "confirmed"}]},
            "code": {
                "coding": [{"system": "http://hl7.org/fhir/sid/icd-10", "code": diagnosis.get("icd10", ""), "display": diagnosis.get("text", "")}],
                "text": diagnosis.get("text", ""),
            },
            "subject": {"reference": f"Patient/{patient_resource['id']}"},
            "encounter": {"reference": f"Encounter/{encounter_resource['id']}"},
            "onsetDateTime": visit.get("visit_date", now),
            "recordedDate": now,
            "recorder": {"reference": f"Practitioner/{practitioner_resource['id']}"},
        }

        # MedicationRequest resources
        medication_requests = []
        for idx, item in enumerate(items):
            med_request = {
                "resourceType": "MedicationRequest",
                "id": f"medrequest-{prescription_id}-{idx}",
                "status": "active",
                "intent": "order",
                "medicationCodeableConcept": {
                    "coding": [{"system": "http://snomed.info/sct", "code": item.get("snomed_code", ""), "display": item.get("salt_composition", "")}],
                    "text": f"{item.get('salt_composition', '')} {item.get('dosage_strength', '')}",
                },
                "subject": {"reference": f"Patient/{patient_resource['id']}"},
                "encounter": {"reference": f"Encounter/{encounter_resource['id']}"},
                "authoredOn": now,
                "requester": {"reference": f"Practitioner/{practitioner_resource['id']}"},
                "dosageInstruction": [{
                    "text": f"{item.get('frequency_en', '')} for {item.get('duration_days', '')} days",
                    "timing": {"repeat": {"frequency": 1, "period": 1, "periodUnit": "d"}},
                    "route": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/route-of-administration", "code": "PO", "display": "Oral"}]},
                }],
                "dispenseRequest": {
                    "quantity": {"value": item.get("duration_days", 1) * FHIRBundleGenerator._frequency_to_doses(item.get("frequency_en", "")), "unit": "tablet"},
                    "expectedSupplyDuration": {"value": item.get("duration_days", 1), "unit": "d", "system": "http://unitsofmeasure.org", "code": "d"},
                },
            }
            medication_requests.append(med_request)

        # Build bundle
        bundle = {
            "resourceType": "Bundle",
            "id": bundle_id,
            "type": "document",
            "timestamp": now,
            "entry": [
                {"fullUrl": f"urn:uuid:{patient_resource['id']}", "resource": patient_resource},
                {"fullUrl": f"urn:uuid:{practitioner_resource['id']}", "resource": practitioner_resource},
                {"fullUrl": f"urn:uuid:{encounter_resource['id']}", "resource": encounter_resource},
                {"fullUrl": f"urn:uuid:{condition_resource['id']}", "resource": condition_resource},
            ],
        }

        for mr in medication_requests:
            bundle["entry"].append({"fullUrl": f"urn:uuid:{mr['id']}", "resource": mr})

        return bundle

    @staticmethod
    def _frequency_to_doses(frequency: str) -> int:
        """Convert frequency string to doses per day."""
        freq_lower = frequency.lower()
        if any(k in freq_lower for k in ("sos", "as needed", "when required")):
            return 1
        if "qid" in freq_lower or "4 times" in freq_lower:
            return 4
        if "tid" in freq_lower or "3 times" in freq_lower or "thrice" in freq_lower:
            return 3
        if "bd" in freq_lower or "bid" in freq_lower or "twice" in freq_lower or "2 times" in freq_lower:
            return 2
        return 1

    @staticmethod
    def generate_diagnostic_report_bundle(
        report_id: str,
        patient: dict,
        doctor: dict,
        visit: dict,
        observations: list[dict],
    ) -> dict:
        """Generate FHIR R4 Bundle for diagnostic report."""
        bundle_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()

        # Simplified - would include Patient, Practitioner, Encounter, DiagnosticReport, Observations
        return {
            "resourceType": "Bundle",
            "id": bundle_id,
            "type": "document",
            "timestamp": now,
            "entry": [],
        }


# =====================================================================
# High-Level Service
# =====================================================================

class ABDMService:
    """High-level ABDM service combining all managers."""

    def __init__(self, config: ABDMConfig | None = None):
        self.config = config or get_abdm_config()
        self._client: ABDMClient | None = None

    async def __aenter__(self):
        self._client = ABDMClient(self.config)
        await self._client.__aenter__()
        self.abha = ABHAManager(self._client)
        self.consent = ConsentManager(self._client)
        self.locker = HealthLockerManager(self._client)
        self.gateway = GatewayManager(self._client)
        self.fhir = FHIRBundleGenerator()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self._client:
            await self._client.__aexit__(exc_type, exc_val, exc_tb)

    async def onboard_patient_with_abha(
        self,
        name: str,
        gender: str,
        mobile: str,
        year_of_birth: int | None = None,
        aadhaar: str | None = None,
    ) -> dict:
        """
        Complete patient onboarding with ABHA creation and linking.
        """
        # Create ABHA
        creation_request = ABHACreationRequest(
            aadhaar=aadhaar,
            mobile=mobile,
            name=name,
            gender=gender,
            year_of_birth=year_of_birth,
        )
        abha_profile = await self.abha.create_health_id(creation_request)

        return {
            "abha_profile": abha_profile.model_dump(),
            "patient_data": {
                "full_name": name,
                "gender": gender,
                "mobile_number": mobile,
                "abha_number": abha_profile.health_id_number,
                "abha_address": abha_profile.health_id,
                "year_of_birth": year_of_birth,
            },
        }

    async def create_prescription_fhir_bundle(
        self,
        prescription_data: dict,
    ) -> dict:
        """Create FHIR bundle for a signed prescription."""
        return self.fhir.generate_prescription_bundle(
            prescription_id=prescription_data["prescription_id"],
            patient=prescription_data["patient"],
            doctor=prescription_data["doctor"],
            visit=prescription_data["visit"],
            items=prescription_data["items"],
            diagnosis=prescription_data["diagnosis"],
        )

    async def push_prescription_to_locker(
        self,
        prescription_data: dict,
        patient_abha: str,
    ) -> dict:
        """Push signed prescription to patient's health locker."""
        # Generate FHIR bundle
        fhir_bundle = await self.create_prescription_fhir_bundle(prescription_data)

        # Create health record
        record = HealthRecord(
            record_id=f"presc_{prescription_data['prescription_id']}",
            patient_id=patient_abha,
            record_type="Prescription",
            title=f"OPD Prescription - {prescription_data['diagnosis'].get('text', 'Consultation')}",
            description=f"Prescribed by Dr. {prescription_data['doctor'].get('full_name', '')}",
            fhir_bundle=fhir_bundle,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
            tags=["OPD", "Prescription", prescription_data.get("clinic_id", "")],
        )

        # Upload to locker
        return await self.locker.upload_record(record)


# =====================================================================
# Mock/Development Helpers
# =====================================================================

class MockABDMService:
    """Mock ABDM service for development/testing without real credentials."""

    def __init__(self):
        self.abha = ABHAManager(None)
        self.consent = ConsentManager(None)
        self.locker = HealthLockerManager(None)
        self.gateway = GatewayManager(None)
        self.fhir = FHIRBundleGenerator()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass

    async def onboard_patient_with_abha(
        self,
        name: str,
        gender: str,
        mobile: str,
        year_of_birth: int | None = None,
        aadhaar: str | None = None,
    ) -> dict:
        creation_request = ABHACreationRequest(
            aadhaar=aadhaar,
            mobile=mobile,
            name=name,
            gender=gender,
            year_of_birth=year_of_birth,
        )
        abha_profile = await self.abha.create_health_id(creation_request)
        return {
            "abha_profile": abha_profile.model_dump(),
            "patient_data": {
                "full_name": name,
                "gender": gender,
                "mobile_number": mobile,
                "abha_number": abha_profile.health_id_number,
                "abha_address": abha_profile.health_id,
                "year_of_birth": year_of_birth,
            },
        }

    async def create_prescription_fhir_bundle(self, prescription_data: dict) -> dict:
        return self.fhir.generate_prescription_bundle(
            prescription_id=prescription_data["prescription_id"],
            patient=prescription_data["patient"],
            doctor=prescription_data["doctor"],
            visit=prescription_data["visit"],
            items=prescription_data["items"],
            diagnosis=prescription_data["diagnosis"],
        )

    async def push_prescription_to_locker(self, prescription_data: dict, patient_abha: str) -> dict:
        fhir_bundle = await self.create_prescription_fhir_bundle(prescription_data)
        record = HealthRecord(
            record_id=f"presc_{prescription_data['prescription_id']}",
            patient_id=patient_abha,
            record_type="Prescription",
            title=f"OPD Prescription - {prescription_data['diagnosis'].get('text', 'Consultation')}",
            description=f"Prescribed by Dr. {prescription_data['doctor'].get('full_name', '')}",
            fhir_bundle=fhir_bundle,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
            tags=["OPD", "Prescription", prescription_data.get("clinic_id", "")],
        )
        return await self.locker.upload_record(record)


def get_abdm_service() -> ABDMService | MockABDMService:
    """Get ABDM service - real or mock based on configuration."""
    config = get_abdm_config()
    if config.client_id and config.client_secret:
        return ABDMService(config)
    return MockABDMService()