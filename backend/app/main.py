from sqlalchemy.orm import selectinload
from app.price_comparator import BasketCompareRequest, compare_basket_prices, SplitOrderRequest, evaluate_six_month_validity, PHARMACY_APIS_AVAILABLE
import hashlib
import uuid
import json
import secrets
import jwt
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone, timedelta
from typing import Dict, Set, Optional
from fastapi import FastAPI, Depends, HTTPException, status, WebSocket, WebSocketDisconnect, Header
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from passlib.context import CryptContext

from app.config import settings
from app.auth import StaffActor, create_access_token, hash_password, require_roles, verify_password
from app.db import engine, get_db
from app.models import (
    Base, StaffAccount, StaffRole, VisitStatus, DrugScheduleClass,
    Patient, PatientConsent, OPDVisit, Prescription, PrescriptionItem
)
from app.state_machine import (
    assert_valid_transition,
    record_vitals_and_assign_token,
    evaluate_pharmacy_reorder_eligibility,
    _estimate_daily_frequency,
)
from app.abdm import (
    ABDMService,
    MockABDMService,
    get_abdm_service,
    ABHACreationRequest,
    ConsentRequest,
    HealthRecord,
)
from app.rx_copilot import parse_prescription_text, ParsePrescriptionResponse


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await engine.dispose()


app = FastAPI(title="ArogyaSync OPD & Rx Core API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =====================================================================
# WebSocket Connection Manager for Real-Time Updates
# =====================================================================

class ConnectionManager:
    """Manages WebSocket connections by clinic and role."""

    def __init__(self):
        # clinic_id -> { "patient": set[WebSocket], "staff": set[WebSocket] }
        self.active_connections: Dict[str, Dict[str, Set[WebSocket]]] = {}

    async def connect(self, websocket: WebSocket, clinic_id: str, role: str):
        await websocket.accept()
        if clinic_id not in self.active_connections:
            self.active_connections[clinic_id] = {"patient": set(), "staff": set()}
        self.active_connections[clinic_id][role].add(websocket)

    def disconnect(self, websocket: WebSocket, clinic_id: str, role: str):
        if clinic_id in self.active_connections:
            self.active_connections[clinic_id][role].discard(websocket)
            if not self.active_connections[clinic_id]["patient"] and not self.active_connections[clinic_id]["staff"]:
                del self.active_connections[clinic_id]

    async def broadcast_to_clinic(self, clinic_id: str, role: str, message: dict):
        """Send message to all connections of a specific role in a clinic."""
        if clinic_id in self.active_connections:
            disconnected = set()
            for ws in self.active_connections[clinic_id].get(role, set()):
                try:
                    await ws.send_json(message)
                except Exception:
                    disconnected.add(ws)
            for ws in disconnected:
                self.disconnect(ws, clinic_id, role)

    async def broadcast_to_all_roles(self, clinic_id: str, message: dict):
        """Send message to all connections in a clinic (both patients and staff)."""
        await self.broadcast_to_clinic(clinic_id, "patient", message)
        await self.broadcast_to_clinic(clinic_id, "staff", message)


manager = ConnectionManager()


async def notify_queue_changed(clinic_id: str, event_type: str, visit_data: dict):
    """Notify all connected clients of a queue change."""
    message = {
        "type": "queue_update",
        "event": event_type,
        "clinic_id": clinic_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": visit_data,
    }
    await manager.broadcast_to_all_roles(clinic_id, message)


async def notify_vitals_updated(clinic_id: str, visit_id: str, vitals: dict):
    """Notify staff of vitals update."""
    message = {
        "type": "vitals_update",
        "clinic_id": clinic_id,
        "visit_id": visit_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": vitals,
    }
    await manager.broadcast_to_clinic(clinic_id, "staff", message)


def hash_identity_token(raw_token: str | None) -> str | None:
    if not raw_token:
        return None
    salted = f"{settings.identity_hash_salt}:{raw_token.strip()}".encode("utf-8")
    return hashlib.sha256(salted).hexdigest()


# Portal credentials hashing
portal_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def generate_portal_login_id(uhid: str) -> str:
    """Generate unique portal login ID from UHID."""
    suffix = uhid[-6:].upper() if len(uhid) >= 6 else uhid.upper()
    return f"PT-{suffix}"


def generate_portal_passcode() -> str:
    """Generate 6-digit numeric passcode."""
    return f"{secrets.randbelow(900000) + 100000:06d}"


def hash_portal_passcode(passcode: str) -> str:
    """Hash passcode with bcrypt."""
    return portal_pwd_context.hash(passcode)


def verify_portal_passcode(passcode: str, hashed: str) -> bool:
    """Verify passcode against bcrypt hash."""
    return portal_pwd_context.verify(passcode, hashed)


def create_patient_access_token(patient_id: uuid.UUID, patient_name: str, expires_minutes: int = 43200) -> str:
    """Create JWT for patient portal access (default 30 days)."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(patient_id),
        "role": "PATIENT",
        "patient_name": patient_name,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expires_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")


class ReceptionVisitCreate(BaseModel):
    clinic_id: str = Field(min_length=1, max_length=36)
    uhid: str = Field(min_length=1, max_length=32)
    full_name: str = Field(min_length=1, max_length=120)
    mobile_number: str = Field(min_length=8, max_length=15)
    gender: str = Field(min_length=1, max_length=16)
    abha_number: str | None = None
    abha_address: str | None = None
    optional_kyc_ref: str | None = None
    receipt_number: str | None = Field(default=None, max_length=40)
    fee_amount_inr: float = Field(ge=0)
    consent_granted: bool = True


class VitalsInput(BaseModel):
    bp_systolic: int | None = None
    bp_diastolic: int | None = None
    pulse_bpm: int | None = None
    spo2_percent: int | None = None
    temp_fahrenheit: float | None = None
    height_cm: float | None = None
    weight_kg: float | None = None
    bmi: float | None = None


class WorkupInput(BaseModel):
    chief_complaint: str
    workup_notes: str | None = None
    known_allergies: str | None = None
    mark_ready_for_doctor: bool = True


class RxItemInput(BaseModel):
    salt_composition: str
    brand_name: str
    dosage_strength: str
    frequency_en: str
    frequency_hi: str
    duration_days: int = Field(ge=1)
    tapering_instructions: str | None = None
    schedule_class: DrugScheduleClass = DrugScheduleClass.SCHEDULE_H
    max_refills_allowed: int = Field(default=0, ge=0)
    verbatim_transcript_quote: str | None = None


class PrescriptionCreateInput(BaseModel):
    diagnosis_icd10: str | None = None
    diagnosis_text: str
    items: list[RxItemInput]


class DispenseInput(BaseModel):
    prescription_item_id: uuid.UUID


class CustomDispenseInput(BaseModel):
    prescription_item_id: uuid.UUID
    custom_quantity: int = Field(ge=1, description="Custom quantity to dispense")
    notes: str | None = None


@app.get("/health")
async def health():
    return {"status": "ok", "service": "arogyasync-opd-core"}


class StaffLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)
    expires_minutes: int = Field(default=480, ge=5, le=1440)


class StaffCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    full_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=256)
    role: StaffRole
    clinic_id: str | None = Field(default=None, max_length=36)


async def _authenticate_staff(db: AsyncSession, username: str, password: str, expires_minutes: int) -> dict:
    stmt = select(StaffAccount).where(StaffAccount.username == username.strip().lower())
    account = (await db.execute(stmt)).scalar_one_or_none()
    if account is None or not account.is_active or not verify_password(password, account.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password, or inactive account",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = create_access_token(
        staff_id=account.id,
        username=account.username,
        role=account.role,
        clinic_id=account.clinic_id,
        expires_minutes=expires_minutes,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "role": account.role.value,
        "staff_id": str(account.id),
        "username": account.username,
        "full_name": account.full_name,
        "clinic_id": account.clinic_id,
    }


@app.post("/auth/login")
async def login_staff(payload: StaffLoginRequest, db: AsyncSession = Depends(get_db)):
    return await _authenticate_staff(db, payload.username, payload.password, payload.expires_minutes)


@app.post("/auth/token")
async def issue_staff_token(payload: StaffLoginRequest, db: AsyncSession = Depends(get_db)):
    return await _authenticate_staff(db, payload.username, payload.password, payload.expires_minutes)


@app.get("/auth/me")
async def get_current_staff_profile(actor: StaffActor = Depends(require_roles(*StaffRole))):
    return {
        "staff_id": str(actor.staff_id),
        "username": actor.username,
        "role": actor.role.value,
        "clinic_id": actor.clinic_id,
    }


class StaffUpdateRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    is_active: bool | None = None
    role: StaffRole | None = None
    clinic_id: str | None = Field(default=None, min_length=1, max_length=64)
    full_name: str | None = Field(default=None, min_length=2, max_length=120)


async def _apply_staff_update(
    db: AsyncSession,
    actor: StaffActor,
    username: str,
    *,
    is_active: bool | None = None,
    role: StaffRole | None = None,
    clinic_id: str | None = None,
    full_name: str | None = None,
) -> dict:
    normalized_username = username.strip().lower()
    account = (
        await db.execute(select(StaffAccount).where(StaffAccount.username == normalized_username))
    ).scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Staff account not found")

    if is_active is False and account.username == actor.username:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot deactivate the currently signed-in admin account",
        )

    if is_active is not None:
        account.is_active = is_active
    if role is not None:
        account.role = role
    if clinic_id is not None and clinic_id.strip():
        account.clinic_id = clinic_id.strip()
    if full_name is not None and full_name.strip():
        account.full_name = full_name.strip()

    await db.commit()
    await db.refresh(account)
    return {
        "staff_id": str(account.id),
        "username": account.username,
        "full_name": account.full_name,
        "role": account.role.value,
        "clinic_id": account.clinic_id,
        "is_active": account.is_active,
    }


@app.patch("/auth/staff")
async def update_staff_account(
    payload: StaffUpdateRequest,
    db: AsyncSession = Depends(get_db),
    actor: StaffActor = Depends(require_roles(StaffRole.ADMIN)),
):
    return await _apply_staff_update(
        db,
        actor,
        payload.username,
        is_active=payload.is_active,
        role=payload.role,
        clinic_id=payload.clinic_id,
        full_name=payload.full_name,
    )


@app.post("/auth/staff/{username}/deactivate")
async def deactivate_staff_account(
    username: str,
    db: AsyncSession = Depends(get_db),
    actor: StaffActor = Depends(require_roles(StaffRole.ADMIN)),
):
    return await _apply_staff_update(db, actor, username, is_active=False)


@app.post("/auth/staff", status_code=status.HTTP_201_CREATED)
async def create_staff_account(
    payload: StaffCreateRequest,
    db: AsyncSession = Depends(get_db),
    actor: StaffActor = Depends(require_roles(StaffRole.ADMIN)),
):
    normalized_username = payload.username.strip().lower()
    existing = (
        await db.execute(select(StaffAccount).where(StaffAccount.username == normalized_username))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already exists")

    account = StaffAccount(
        username=normalized_username,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        clinic_id=payload.clinic_id,
        is_active=True,
    )
    db.add(account)
    await db.commit()
    await db.refresh(account)
    return {
        "staff_id": str(account.id),
        "username": account.username,
        "full_name": account.full_name,
        "role": account.role.value,
        "clinic_id": account.clinic_id,
        "is_active": account.is_active,
    }


@app.post("/reception/visits", status_code=status.HTTP_201_CREATED)
async def create_receipt_visit(
    payload: ReceptionVisitCreate,
    db: AsyncSession = Depends(get_db),
    actor: StaffActor = Depends(require_roles(StaffRole.RECEPTION)),
):
    patient, _matched_by = await _resolve_patient_by_keys(
        db,
        abha_id=payload.abha_number or payload.abha_address,
        kyc_ref=payload.optional_kyc_ref,
        mobile_number=payload.mobile_number,
        uhid=payload.uhid,
    )
    portal_login_id = None
    portal_passcode = None
    if patient is None:
        patient = Patient(
            uhid=payload.uhid,
            full_name=payload.full_name,
            mobile_number=payload.mobile_number,
            abha_number=payload.abha_number,
            abha_address=payload.abha_address,
            identity_token_hash=hash_identity_token(payload.optional_kyc_ref),
            gender=payload.gender,
        )
        db.add(patient)
        await db.flush()
        # Generate portal credentials for new patient
        portal_login_id = generate_portal_login_id(payload.uhid)
        # Ensure uniqueness
        existing = (await db.execute(select(Patient.id).where(Patient.portal_login_id == portal_login_id))).scalar_one_or_none()
        if existing:
            portal_login_id = f"PT-{uuid.uuid4().hex[:8].upper()}"
        portal_passcode = generate_portal_passcode()
        patient.portal_login_id = portal_login_id
        patient.portal_passcode_hash = hash_portal_passcode(portal_passcode)
    else:
        cleaned_name = payload.full_name.strip()
        if cleaned_name and patient.full_name != cleaned_name:
            patient.full_name = cleaned_name
        if payload.mobile_number.strip():
            patient.mobile_number = payload.mobile_number.strip()
        if payload.gender.strip():
            patient.gender = payload.gender.strip()
        if payload.abha_number and not patient.abha_number:
            patient.abha_number = payload.abha_number.strip()
        if payload.abha_address and not patient.abha_address:
            patient.abha_address = payload.abha_address.strip()
        kyc_hash = hash_identity_token(payload.optional_kyc_ref)
        if kyc_hash and not patient.identity_token_hash:
            patient.identity_token_hash = kyc_hash
        # Generate/regenerate portal credentials on every receipt creation
        # Always generate a new passcode (plaintext returned once, hashed stored)
        if not patient.portal_login_id:
            portal_login_id = generate_portal_login_id(payload.uhid)
            existing = (await db.execute(select(Patient.id).where(Patient.portal_login_id == portal_login_id))).scalar_one_or_none()
            if existing:
                portal_login_id = f"PT-{uuid.uuid4().hex[:8].upper()}"
            patient.portal_login_id = portal_login_id
        else:
            portal_login_id = patient.portal_login_id
        # Always generate a fresh passcode for this visit
        portal_passcode = generate_portal_passcode()
        patient.portal_passcode_hash = hash_portal_passcode(portal_passcode)

    # Include portal_login_id in WebSocket notification for existing patients too
    consent = PatientConsent(
        patient_id=patient.id,
        purpose="OPD_CONSULTATION_AND_PHARMACY_LOOKUP",
        granted=payload.consent_granted,
        captured_by_staff_id=actor.staff_id,
    )
    db.add(consent)

    from sqlalchemy.exc import IntegrityError

    async def _next_unique_receipt(requested: str | None) -> str:
        candidate = (requested or "").strip()
        if not candidate:
            ymd = datetime.now(timezone.utc).strftime("%Y%m%d")
            candidate = f"RCPT-{ymd}-{uuid.uuid4().hex[:6].upper()}"
        while True:
            exists = (
                await db.execute(select(OPDVisit.id).where(OPDVisit.receipt_number == candidate))
            ).scalar_one_or_none()
            if exists is None:
                return candidate
            ymd = datetime.now(timezone.utc).strftime("%Y%m%d")
            candidate = f"RCPT-{ymd}-{uuid.uuid4().hex[:6].upper()}"

    receipt_no = await _next_unique_receipt(payload.receipt_number)
    for _attempt in range(5):
        visit = OPDVisit(
            clinic_id=payload.clinic_id,
            patient_id=patient.id,
            receipt_number=receipt_no,
            fee_amount_inr=payload.fee_amount_inr,
            status=VisitStatus.RECEIPT_GENERATED,
        )
        db.add(visit)
        try:
            await db.commit()
            await db.refresh(visit)
            break
        except IntegrityError:
            await db.rollback()
            db.add(patient)
            db.add(consent)
            receipt_no = await _next_unique_receipt(None)
    else:
        raise HTTPException(status_code=409, detail="Could not allocate a unique receipt number")

    # Notify WebSocket clients of new visit in queue
    ws_payload = {
        "visit_id": str(visit.id),
        "token_number": visit.token_number,
        "status": visit.status.value,
        "receipt_number": visit.receipt_number,
        "patient_name": patient.full_name,
        "mobile_number": patient.mobile_number,
        "uhid": patient.uhid,
    }
    if portal_login_id:
        ws_payload["portal_login_id"] = portal_login_id
    if portal_passcode:
        ws_payload["portal_passcode"] = portal_passcode
    await notify_queue_changed(payload.clinic_id, "visit_created", ws_payload)

    response = {"visit_id": str(visit.id), "receipt_number": visit.receipt_number, "status": visit.status.value}
    if portal_login_id:
        response["portal_login_id"] = portal_login_id
    if portal_passcode:
        response["portal_passcode"] = portal_passcode
    return response


@app.post("/nursing/visits/{visit_id}/vitals-token")
async def nursing_vitals_token(
    visit_id: uuid.UUID,
    payload: VitalsInput,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(require_roles(StaffRole.NURSE)),
):
    visit = (await db.execute(select(OPDVisit).where(OPDVisit.id == visit_id))).scalar_one_or_none()
    if visit is None:
        raise HTTPException(status_code=404, detail="Visit not found")
    updated = await record_vitals_and_assign_token(db, visit, payload.model_dump(exclude_none=True))
    await db.commit()
    await db.refresh(updated)

    # Notify WebSocket clients of vitals update and token assignment
    await notify_queue_changed(updated.clinic_id, "vitals_recorded", {
        "visit_id": str(updated.id),
        "token_number": updated.token_number,
        "status": updated.status.value,
        "receipt_number": updated.receipt_number,
    })
    await notify_vitals_updated(updated.clinic_id, str(updated.id), {
        "bp_systolic": updated.bp_systolic,
        "bp_diastolic": updated.bp_diastolic,
        "pulse_bpm": updated.pulse_bpm,
        "spo2_percent": updated.spo2_percent,
        "temp_fahrenheit": updated.temp_fahrenheit,
        "height_cm": updated.height_cm,
        "weight_kg": updated.weight_kg,
        "bmi": updated.bmi,
    })

    return {"visit_id": str(updated.id), "token_number": updated.token_number, "status": updated.status.value}


@app.post("/workup/visits/{visit_id}/intake")
async def workup_intake(
    visit_id: uuid.UUID,
    payload: WorkupInput,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(require_roles(StaffRole.WORKUP_DOC)),
):
    visit = (await db.execute(select(OPDVisit).where(OPDVisit.id == visit_id))).scalar_one_or_none()
    if visit is None:
        raise HTTPException(status_code=404, detail="Visit not found")
    target_status = VisitStatus.READY_FOR_DOCTOR if payload.mark_ready_for_doctor else VisitStatus.WORKUP_IN_PROGRESS
    assert_valid_transition(visit.status, target_status)
    visit.chief_complaint = payload.chief_complaint
    visit.workup_notes = payload.workup_notes
    visit.known_allergies = payload.known_allergies
    visit.status = target_status
    await db.commit()
    await db.refresh(visit)

    # Notify WebSocket clients of workup completion / handoff
    await notify_queue_changed(visit.clinic_id, "workup_completed", {
        "visit_id": str(visit.id),
        "token_number": visit.token_number,
        "status": visit.status.value,
        "receipt_number": visit.receipt_number,
        "chief_complaint": visit.chief_complaint,
        "workup_notes": visit.workup_notes,
    })

    return {"visit_id": str(visit.id), "status": visit.status.value}


@app.post("/doctor/visits/{visit_id}/start-consultation")
async def start_consultation(
    visit_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(require_roles(StaffRole.MAIN_DOC)),
):
    visit = (await db.execute(select(OPDVisit).where(OPDVisit.id == visit_id))).scalar_one_or_none()
    if visit is None:
        raise HTTPException(status_code=404, detail="Visit not found")
    assert_valid_transition(visit.status, VisitStatus.IN_CONSULTATION)
    visit.status = VisitStatus.IN_CONSULTATION
    await db.commit()
    await db.refresh(visit)

    # Notify WebSocket clients of consultation start
    await notify_queue_changed(visit.clinic_id, "consultation_started", {
        "visit_id": str(visit.id),
        "token_number": visit.token_number,
        "status": visit.status.value,
        "receipt_number": visit.receipt_number,
    })

    return {"visit_id": str(visit.id), "status": visit.status.value}


# --- DEV REAL-TIME RX PRICE COMPARISON PIPELINE ---
from app.models import PrescriptionPriceCheck, PrescriptionPriceQuote
from app.price_comparator import RxLineInput, compare_prescription_prices


class UploadedRxItemInput(BaseModel):
    salt_composition: str
    brand_name: str
    dosage_strength: str
    frequency_en: str = "Once daily"
    duration_days: int = 5
    schedule_class: DrugScheduleClass = DrugScheduleClass.SCHEDULE_H


class UploadedPrescriptionInput(BaseModel):
    prescription_id: uuid.UUID | None = None
    issued_at: datetime | None = None
    raw_text_or_note: str | None = None
    items: list[UploadedRxItemInput]


async def _persist_price_comparison(
    db: AsyncSession,
    *,
    prescription_id: uuid.UUID | None,
    source_type: str,
    issued_at: datetime,
    items: list[RxLineInput],
) -> dict:
    result = await compare_prescription_prices(items=items, issued_at=issued_at)
    check = PrescriptionPriceCheck(
        prescription_id=prescription_id,
        source_type=source_type,
        valid_until=result["valid_until"],
        is_within_6m=result["is_within_6m"],
        best_platform=result["best_platform"],
        best_total_inr=result["best_total_inr"],
        highest_total_inr=result["highest_total_inr"],
        estimated_savings_inr=result["estimated_savings_inr"],
    )
    db.add(check)
    await db.flush()

    for q in result["quotes"]:
        db.add(
            PrescriptionPriceQuote(
                price_check_id=check.id,
                canonical_salt_key=q.canonical_salt_key,
                brand_name=q.brand_name,
                dosage_strength=q.dosage_strength,
                required_units=q.required_units,
                platform_name=q.platform_name,
                platform_channel=q.platform_channel,
                unit_price_inr=q.unit_price_inr,
                delivery_fee_inr=q.delivery_fee_inr,
                total_line_inr=q.total_line_inr,
                in_stock=q.in_stock,
                is_best_for_item=q.is_best_for_item,
            )
        )
    await db.commit()
    await db.refresh(check)
    return {
        "price_check_id": str(check.id),
        "source_type": check.source_type,
        "valid_until": check.valid_until.isoformat(),
        "is_within_6m": check.is_within_6m,
        "best_platform": check.best_platform,
        "best_total_inr": check.best_total_inr,
        "highest_total_inr": check.highest_total_inr,
        "estimated_savings_inr": check.estimated_savings_inr,
        "platform_totals_inr": result["platform_totals_inr"],
        "quotes_count": len(result["quotes"]),
    }


@app.post("/doctor/visits/{visit_id}/sign-rx", status_code=status.HTTP_201_CREATED)
async def sign_prescription(
    visit_id: uuid.UUID,
    payload: PrescriptionCreateInput,
    db: AsyncSession = Depends(get_db),
    actor: StaffActor = Depends(require_roles(StaffRole.MAIN_DOC)),
):
    visit = (await db.execute(select(OPDVisit).where(OPDVisit.id == visit_id))).scalar_one_or_none()
    if visit is None:
        raise HTTPException(status_code=404, detail="Visit not found")
    assert_valid_transition(visit.status, VisitStatus.RX_SIGNED)

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rx = Prescription(
        visit_id=visit.id,
        patient_id=visit.patient_id,
        doctor_id=actor.staff_id,
        diagnosis_icd10=payload.diagnosis_icd10,
        diagnosis_text=payload.diagnosis_text,
        signed_at=now,
        valid_until=now + timedelta(days=180),
        is_locked=True,
    )
    for item in payload.items:
        rx.items.append(PrescriptionItem(**item.model_dump()))

    visit.status = VisitStatus.RX_SIGNED
    db.add(rx)
    await db.commit()
    await db.refresh(rx)
    rx_stmt = select(Prescription).options(selectinload(Prescription.items)).where(Prescription.id == rx.id)
    rx = (await db.execute(rx_stmt)).scalar_one()
    price_summary = await _persist_price_comparison(
        db,
        prescription_id=rx.id,
        source_type="SIGNED",
        issued_at=rx.signed_at,
        items=[
            RxLineInput(
                salt_composition=i.salt_composition,
                brand_name=i.brand_name,
                dosage_strength=i.dosage_strength,
                frequency_en=i.frequency_en,
                duration_days=i.duration_days,
                schedule_class=i.schedule_class,
            )
            for i in rx.items
        ],
    )

    # Notify WebSocket clients of prescription signed
    await notify_queue_changed(visit.clinic_id, "prescription_signed", {
        "visit_id": str(visit.id),
        "prescription_id": str(rx.id),
        "token_number": visit.token_number,
        "status": visit.status.value,
        "receipt_number": visit.receipt_number,
        "diagnosis_text": rx.diagnosis_text,
        "items_count": len(rx.items),
    })

    return {
        "prescription_id": str(rx.id),
        "valid_until": rx.valid_until.isoformat(),
        "status": visit.status.value,
        "price_comparison": price_summary,
    }


@app.get("/prescriptions/{prescription_id}/price-comparison")
async def get_prescription_price_comparison(
    prescription_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
):
    check = (
        await db.execute(
            select(PrescriptionPriceCheck)
            .where(PrescriptionPriceCheck.prescription_id == prescription_id)
            .order_by(PrescriptionPriceCheck.checked_at.desc())
        )
    ).scalars().first()
    if check is None:
        raise HTTPException(status_code=404, detail="Price comparison not found for prescription")

    quotes = (
        await db.execute(
            select(PrescriptionPriceQuote)
            .where(PrescriptionPriceQuote.price_check_id == check.id)
            .order_by(PrescriptionPriceQuote.total_line_inr.asc())
        )
    ).scalars().all()

    return {
        "price_check_id": str(check.id),
        "prescription_id": str(check.prescription_id) if check.prescription_id else None,
        "source_type": check.source_type,
        "valid_until": check.valid_until.isoformat(),
        "is_within_6m": check.is_within_6m,
        "best_platform": check.best_platform,
        "best_total_inr": check.best_total_inr,
        "highest_total_inr": check.highest_total_inr,
        "estimated_savings_inr": check.estimated_savings_inr,
        "checked_at": check.checked_at.isoformat(),
        "quotes": [
            {
                "id": str(q.id),
                "canonical_salt_key": q.canonical_salt_key,
                "brand_name": q.brand_name,
                "dosage_strength": q.dosage_strength,
                "required_units": q.required_units,
                "platform_name": q.platform_name,
                "platform_channel": q.platform_channel,
                "unit_price_inr": q.unit_price_inr,
                "delivery_fee_inr": q.delivery_fee_inr,
                "total_line_inr": q.total_line_inr,
                "in_stock": q.in_stock,
                "is_best_for_item": q.is_best_for_item,
            }
            for q in quotes
        ],
    }


@app.post("/prescriptions/upload", status_code=status.HTTP_201_CREATED)
async def upload_prescription_and_compare_prices(
    payload: UploadedPrescriptionInput,
    db: AsyncSession = Depends(get_db),
):
    issued = payload.issued_at or datetime.now(timezone.utc).replace(tzinfo=None)
    summary = await _persist_price_comparison(
        db,
        prescription_id=payload.prescription_id,
        source_type="UPLOADED",
        issued_at=issued,
        items=[
            RxLineInput(
                salt_composition=i.salt_composition,
                brand_name=i.brand_name,
                dosage_strength=i.dosage_strength,
                frequency_en=i.frequency_en,
                duration_days=i.duration_days,
                schedule_class=i.schedule_class,
            )
            for i in payload.items
        ],
    )
    return {"status": "PROCESSED", "price_comparison": summary}


@app.get("/pharmacy/patients/{mobile_number}/prescriptions-6m")
async def pharmacy_six_month_lookup(
    mobile_number: str,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(require_roles(StaffRole.PHARMACIST)),
):
    patients = (await db.execute(select(Patient).where(Patient.mobile_number == mobile_number))).scalars().all()
    if not patients:
        return {"mobile_number": mobile_number, "prescriptions": []}

    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=180)
    results = []
    for p in patients:
        rxs = (
            await db.execute(
                select(Prescription).where(Prescription.patient_id == p.id, Prescription.signed_at >= cutoff)
            )
        ).scalars().all()
        for rx in rxs:
            rx_items = (
                await db.execute(select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id))
            ).scalars().all()
            results.append({
                "prescription_id": str(rx.id),
                "patient_name": p.full_name,
                "signed_at": rx.signed_at.isoformat(),
                "valid_until": rx.valid_until.isoformat(),
                "items": [
                    {
                        "id": str(it.id),
                        "salt_composition": it.salt_composition,
                        "brand_name": it.brand_name,
                        "dosage_strength": it.dosage_strength,
                        "schedule_class": it.schedule_class.value,
                        "dispensed_count": it.dispensed_count,
                        "eligibility": evaluate_pharmacy_reorder_eligibility(rx, it),
                    }
                    for it in rx_items
                ],
            })
    return {"mobile_number": mobile_number, "prescriptions": results}


@app.post("/pharmacy/dispense")
async def pharmacy_dispense_item(
    payload: DispenseInput,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(require_roles(StaffRole.PHARMACIST)),
):
    item = (
        await db.execute(select(PrescriptionItem).where(PrescriptionItem.id == payload.prescription_item_id))
    ).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="Prescription item not found")
    rx = (await db.execute(select(Prescription).where(Prescription.id == item.prescription_id))).scalar_one()

    eligibility = evaluate_pharmacy_reorder_eligibility(rx, item)
    if not eligibility["eligible"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"reason": eligibility["reason"], "schedule_class": item.schedule_class.value},
        )

    item.dispensed_count += 1
    visit = (await db.execute(select(OPDVisit).where(OPDVisit.id == rx.visit_id))).scalar_one()
    visit.status = VisitStatus.DISPENSED
    await db.commit()

    # Notify WebSocket clients of dispense completion
    await notify_queue_changed(visit.clinic_id, "dispensed", {
        "visit_id": str(visit.id),
        "prescription_id": str(rx.id),
        "token_number": visit.token_number,
        "status": visit.status.value,
        "receipt_number": visit.receipt_number,
        "item_id": str(item.id),
        "dispensed_count": item.dispensed_count,
    })

    return {"item_id": str(item.id), "dispensed_count": item.dispensed_count, "visit_status": visit.status.value}


@app.post("/pharmacist/dispense-custom")
async def pharmacist_dispense_custom(
    payload: CustomDispenseInput,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(require_roles(StaffRole.PHARMACIST)),
):
    """Dispense a custom quantity for a prescription item (patient-requested quantity)."""
    item = (
        await db.execute(select(PrescriptionItem).where(PrescriptionItem.id == payload.prescription_item_id))
    ).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="Prescription item not found")

    rx = (await db.execute(select(Prescription).where(Prescription.id == item.prescription_id))).scalar_one()

    # Calculate total required units for this item
    # duration_days * frequency_per_day (simplified: assume frequency_en contains daily count)
    # For simplicity, we use the existing dispensed_count logic - total prescribed = dispensed_count + remaining
    # We'll estimate total required from duration and frequency
    total_required = item.duration_days * max(1, _estimate_daily_frequency(item.frequency_en))
    remaining = total_required - item.dispensed_count

    if payload.custom_quantity > remaining:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "Custom quantity exceeds remaining prescribed amount",
                "requested": payload.custom_quantity,
                "remaining": max(0, remaining),
                "total_required": total_required,
                "already_dispensed": item.dispensed_count,
            },
        )

    if payload.custom_quantity <= 0:
        raise HTTPException(status_code=400, detail="Custom quantity must be positive")

    # Check eligibility for the prescription (not per unit)
    eligibility = evaluate_pharmacy_reorder_eligibility(rx, item)
    if not eligibility["eligible"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"reason": eligibility["reason"], "schedule_class": item.schedule_class.value},
        )

    item.dispensed_count += payload.custom_quantity
    visit = (await db.execute(select(OPDVisit).where(OPDVisit.id == rx.visit_id))).scalar_one()
    visit.status = VisitStatus.DISPENSED
    await db.commit()

    # Notify WebSocket clients of dispense completion
    await notify_queue_changed(visit.clinic_id, "dispensed", {
        "visit_id": str(visit.id),
        "prescription_id": str(rx.id),
        "token_number": visit.token_number,
        "status": visit.status.value,
        "receipt_number": visit.receipt_number,
        "item_id": str(item.id),
        "dispensed_count": item.dispensed_count,
        "custom_quantity": payload.custom_quantity,
        "notes": payload.notes,
    })

    return {
        "item_id": str(item.id),
        "dispensed_count": item.dispensed_count,
        "custom_quantity": payload.custom_quantity,
        "remaining": max(0, total_required - item.dispensed_count),
        "visit_status": visit.status.value,
        "notes": payload.notes,
    }


@app.get("/queue/{clinic_id}")
async def get_daily_queue(
    clinic_id: str,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(
        require_roles(StaffRole.RECEPTION, StaffRole.NURSE, StaffRole.WORKUP_DOC, StaffRole.MAIN_DOC)
    ),
):
    from datetime import date

    stmt = (
        select(OPDVisit, Patient)
        .join(Patient, Patient.id == OPDVisit.patient_id)
        .where(OPDVisit.clinic_id == clinic_id, OPDVisit.visit_date == date.today())
        .order_by(OPDVisit.token_number.asc().nulls_last(), OPDVisit.created_at.asc())
    )
    rows = (await db.execute(stmt)).all()
    visit_ids = [v.id for v, _ in rows]
    rx_by_visit: dict[uuid.UUID, uuid.UUID] = {}
    if visit_ids:
        rx_rows = (
            await db.execute(
                select(Prescription.visit_id, Prescription.id)
                .where(Prescription.visit_id.in_(visit_ids))
                .order_by(Prescription.signed_at.desc())
            )
        ).all()
        for v_id, r_id in rx_rows:
            if v_id not in rx_by_visit:
                rx_by_visit[v_id] = r_id

    return {
        "clinic_id": clinic_id,
        "date": date.today().isoformat(),
        "queue": [
            {
                "visit_id": str(v.id),
                "prescription_id": str(rx_by_visit[v.id]) if v.id in rx_by_visit else None,
                "token_number": v.token_number,
                "receipt_number": v.receipt_number,
                "status": v.status.value,
                "patient_name": p.full_name,
                "uhid": p.uhid,
                "vitals": {
                    "bp_systolic": v.bp_systolic,
                    "bp_diastolic": v.bp_diastolic,
                    "pulse_bpm": v.pulse_bpm,
                    "spo2_percent": v.spo2_percent,
                    "temp_fahrenheit": v.temp_fahrenheit,
                    "weight_kg": v.weight_kg,
                    "height_cm": v.height_cm,
                    "bmi": v.bmi,
                },
                "chief_complaint": v.chief_complaint,
            }
            for v, p in rows
        ],
    }


@app.get("/patients/{mobile_number}/history")
async def get_patient_history(
    mobile_number: str,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(
        require_roles(StaffRole.WORKUP_DOC, StaffRole.MAIN_DOC, StaffRole.PHARMACIST)
    ),
):
    patients = (await db.execute(select(Patient).where(Patient.mobile_number == mobile_number))).scalars().all()
    if not patients:
        return {"mobile_number": mobile_number, "records": []}

    records = []
    for p in patients:
        visits = (
            await db.execute(select(OPDVisit).where(OPDVisit.patient_id == p.id).order_by(OPDVisit.created_at.desc()))
        ).scalars().all()
        rxs = (
            await db.execute(select(Prescription).where(Prescription.patient_id == p.id).order_by(Prescription.signed_at.desc()))
        ).scalars().all()
        rx_by_visit = {rx.visit_id: rx for rx in rxs}

        for v in visits:
            linked_rx = rx_by_visit.get(v.id)
            items = []
            if linked_rx:
                items = (
                    await db.execute(select(PrescriptionItem).where(PrescriptionItem.prescription_id == linked_rx.id))
                ).scalars().all()
            records.append({
                "visit_id": str(v.id),
                "visit_date": v.visit_date.isoformat(),
                "patient_name": p.full_name,
                "uhid": p.uhid,
                "status": v.status.value,
                "chief_complaint": v.chief_complaint,
                "known_allergies": v.known_allergies,
                "prescription": None
                if not linked_rx
                else {
                    "prescription_id": str(linked_rx.id),
                    "diagnosis_icd10": linked_rx.diagnosis_icd10,
                    "diagnosis_text": linked_rx.diagnosis_text,
                    "signed_at": linked_rx.signed_at.isoformat(),
                    "valid_until": linked_rx.valid_until.isoformat(),
                    "items": [
                        {
                            "salt_composition": it.salt_composition,
                            "brand_name": it.brand_name,
                            "dosage_strength": it.dosage_strength,
                            "frequency_en": it.frequency_en,
                            "frequency_hi": it.frequency_hi,
                            "duration_days": it.duration_days,
                            "schedule_class": it.schedule_class.value,
                        }
                        for it in items
                    ],
                },
            })
    return {"mobile_number": mobile_number, "records": records}


@app.get("/prescriptions/{prescription_id}/bilingual-fhir")
async def get_bilingual_fhir_prescription(
    prescription_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.PHARMACIST)
    ),
):
    from app.rx_copilot import build_bilingual_rx_payload

    rx = (await db.execute(select(Prescription).where(Prescription.id == prescription_id))).scalar_one_or_none()
    if rx is None:
        raise HTTPException(status_code=404, detail="Prescription not found")

    patient = (await db.execute(select(Patient).where(Patient.id == rx.patient_id))).scalar_one()
    items = (
        await db.execute(select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id))
    ).scalars().all()

    serialized_items = [
        {
            "salt_composition": it.salt_composition,
            "brand_name": it.brand_name,
            "dosage_strength": it.dosage_strength,
            "frequency_en": it.frequency_en,
            "frequency_hi": it.frequency_hi,
            "duration_days": it.duration_days,
            "tapering_instructions": it.tapering_instructions,
            "schedule_class": it.schedule_class.value,
        }
        for it in items
    ]
    return build_bilingual_rx_payload(
        prescription_id=rx.id,
        patient_name=patient.full_name,
        uhid=patient.uhid,
        diagnosis_text=rx.diagnosis_text,
        diagnosis_icd10=rx.diagnosis_icd10,
        items=serialized_items,
    )


@app.get("/prescriptions/{prescription_id}/items")
async def get_prescription_items(
    prescription_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.PHARMACIST, StaffRole.RECEPTION)
    ),
):
    """Get all prescription items with their IDs for a prescription."""
    rx = (await db.execute(select(Prescription).where(Prescription.id == prescription_id))).scalar_one_or_none()
    if rx is None:
        raise HTTPException(status_code=404, detail="Prescription not found")

    items = (
        await db.execute(select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id))
    ).scalars().all()

    return {
        "prescription_id": str(rx.id),
        "items": [
            {
                "id": str(it.id),
                "salt_composition": it.salt_composition,
                "brand_name": it.brand_name,
                "dosage_strength": it.dosage_strength,
                "frequency_en": it.frequency_en,
                "frequency_hi": it.frequency_hi,
                "duration_days": it.duration_days,
                "tapering_instructions": it.tapering_instructions,
                "schedule_class": it.schedule_class.value,
                "max_refills_allowed": it.max_refills_allowed,
                "dispensed_count": it.dispensed_count,
                "verbatim_transcript_quote": it.verbatim_transcript_quote,
            }
            for it in items
        ],
    }


@app.post("/pharmacy/basket-compare")
async def pharmacy_basket_compare(
    payload: BasketCompareRequest,
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION)
    ),
):
    from app.price_comparator import compare_basket_prices

    return compare_basket_prices(payload)


@app.post("/pharmacy/basket-compare-async")
async def pharmacy_basket_compare_async(
    payload: BasketCompareRequest,
    use_real_apis: bool = True,
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION)
    ),
):
    """
    Async basket comparison using real pharmacy APIs when available.
    Falls back to mock data if APIs are not configured or fail.
    """
    from app.price_comparator import compare_basket_prices_async

    return await compare_basket_prices_async(payload, use_real_apis=use_real_apis)


@app.get("/prescriptions/{prescription_id}/basket-compare")
async def compare_saved_prescription_basket(
    prescription_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION)
    ),
):
    from app.price_comparator import BasketCompareRequest, BasketQueryItem, compare_basket_prices

    rx = (await db.execute(select(Prescription).where(Prescription.id == prescription_id))).scalar_one_or_none()
    if rx is None:
        raise HTTPException(status_code=404, detail="Prescription not found")

    items = (
        await db.execute(select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id))
    ).scalars().all()

    if not items:
        raise HTTPException(status_code=400, detail="Prescription has no medication items")

    query_items = [
        BasketQueryItem(
            salt_composition=it.salt_composition,
            dosage_strength=it.dosage_strength,
            quantity_units=max(1, it.duration_days),
        )
        for it in items
    ]
    comparison = compare_basket_prices(BasketCompareRequest(items=query_items))
    return {"prescription_id": str(rx.id), **comparison}


@app.get("/prescriptions/{prescription_id}/basket-compare-async")
async def compare_saved_prescription_basket_async(
    prescription_id: uuid.UUID,
    use_real_apis: bool = True,
    pincode: str | None = None,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION)
    ),
):
    """
    Async basket comparison for saved prescription using real pharmacy APIs when available.
    """
    from app.price_comparator import BasketCompareRequest, BasketQueryItem, compare_basket_prices_async

    rx = (await db.execute(select(Prescription).where(Prescription.id == prescription_id))).scalar_one_or_none()
    if rx is None:
        raise HTTPException(status_code=404, detail="Prescription not found")

    items = (
        await db.execute(select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id))
    ).scalars().all()

    if not items:
        raise HTTPException(status_code=400, detail="Prescription has no medication items")

    query_items = [
        BasketQueryItem(
            salt_composition=it.salt_composition,
            dosage_strength=it.dosage_strength,
            quantity_units=max(1, it.duration_days),
            prescribed_days=it.duration_days,
            frequency_en=it.frequency_en,
        )
        for it in items
    ]
    comparison = await compare_basket_prices_async(BasketCompareRequest(items=query_items, pincode=pincode), use_real_apis=use_real_apis)
    return {"prescription_id": str(rx.id), **comparison}


@app.post("/pharmacy/basket-split-order")
async def pharmacy_basket_split_order(
    payload: SplitOrderRequest,
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION)
    ),
):
    from app.price_comparator import compare_split_order_prices

    return compare_split_order_prices(payload)


@app.post("/pharmacy/basket-split-order-async")
async def pharmacy_basket_split_order_async(
    payload: SplitOrderRequest,
    use_real_apis: bool = True,
    pincode: str | None = None,
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION)
    ),
):
    """
    Async split-order optimization using real pharmacy APIs when available.
    """
    from app.price_comparator import calculate_smart_split_order_async, RxLineInput

    # Convert SplitOrderRequest items to RxLineInput
    rx_items = []
    for item in payload.items:
        rx_items.append(RxLineInput(
            salt_composition=item.salt_composition,
            brand_name=item.salt_composition,  # Use salt as brand for now
            dosage_strength=item.dosage_strength,
            frequency_en=item.frequency_en,
            duration_days=item.prescribed_days or item.quantity_units,
            schedule_class="OTC",
            confirmed_days=item.confirmed_days or payload.confirmed_days,
        ))

    result = await calculate_smart_split_order_async(
        items=rx_items,
        issued_at=datetime.now(timezone.utc),  # Use current time for validity check
        local_bridge_days=payload.local_bridge_days,
        pincode=pincode,
        use_real_apis=use_real_apis,
    )

    return {
        "items": [
            {
                "salt_composition": r.salt_composition,
                "dosage_strength": r.dosage_strength,
                "canonical_salt_key": r.canonical_salt_key,
                "total_required_units": r.total_required_units,
                "local_bridge_units": r.local_bridge_units,
                "online_units": r.online_units,
                "local_packs": r.local_packs,
                "online_packs": r.online_packs,
                "local_total_inr": r.local_total_inr,
                "online_total_inr": r.online_total_inr,
                "combined_total_inr": r.combined_total_inr,
                "best_local_platform": r.best_local_platform,
                "best_online_platform": r.best_online_platform,
                "savings_vs_local_only_inr": r.savings_vs_local_only,
                "savings_vs_online_only_inr": r.savings_vs_online_only,
            }
            for r in result.items
        ],
        "total_local_only_inr": result.total_local_only_inr,
        "total_online_only_inr": result.total_online_only_inr,
        "total_split_order_inr": result.total_split_order_inr,
        "total_savings_vs_local_only_inr": result.total_savings_vs_local_only,
        "total_savings_vs_online_only_inr": result.total_savings_vs_online_only,
        "recommended_strategy": result.recommended_strategy,
        "data_source": "real_api" if PHARMACY_APIS_AVAILABLE and use_real_apis else "mock",
    }


@app.get("/pharmacy/api-status")
async def pharmacy_api_status(
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION, StaffRole.ADMIN)
    ),
):
    """Check which pharmacy APIs are configured and available."""
    from app.price_comparator import PHARMACY_APIS_AVAILABLE
    from app.pharmacy_apis import get_pharmacy_config

    if not PHARMACY_APIS_AVAILABLE:
        return {
            "pharmacy_apis_available": False,
            "configured": {},
            "message": "Pharmacy API module not loaded",
        }

    config = get_pharmacy_config()
    return {
        "pharmacy_apis_available": True,
        "configured": config,
        "any_configured": any(config.values()),
    }


# =====================================================================
# Phase 4: ABDM/ABHA Integration Endpoints
# =====================================================================

@app.get("/abdm/status")
async def abdm_status(
    _: StaffActor = Depends(
        require_roles(StaffRole.ADMIN, StaffRole.MAIN_DOC, StaffRole.PHARMACIST)
    ),
):
    """Check ABDM/ABHA integration status and configuration."""
    from app.abdm import get_abdm_config
    config = get_abdm_config()
    return {
        "abdm_configured": bool(config.client_id and config.client_secret),
        "sandbox_mode": config.sandbox,
        "gateway_url": config.gateway_base_url,
        "health_id_url": config.health_id_base_url,
        "consent_url": config.consent_base_url,
        "locker_url": config.health_locker_base_url,
        "features": {
            "abha_creation": True,
            "abha_linking": True,
            "consent_management": True,
            "health_locker": True,
            "gateway_exchange": True,
            "fhir_bundles": True,
        },
    }


@app.post("/abdm/abha/create")
async def create_abha(
    payload: ABHACreationRequest,
    _: StaffActor = Depends(
        require_roles(StaffRole.RECEPTION, StaffRole.ADMIN, StaffRole.MAIN_DOC)
    ),
):
    """Create a new ABHA (Health ID) for a patient."""
    service = get_abdm_service()
    async with service as svc:
        abha_profile = await svc.abha.create_health_id(payload)
    return {"abha_profile": abha_profile.model_dump()}


@app.post("/abdm/abha/link")
async def link_abha_to_patient(
    patient_id: uuid.UUID,
    abha_number: str,
    abha_address: str | None = None,
    _: StaffActor = Depends(
        require_roles(StaffRole.RECEPTION, StaffRole.ADMIN, StaffRole.MAIN_DOC)
    ),
):
    """Link ABHA to an existing patient record."""
    service = get_abdm_service()
    async with service as svc:
        result = await svc.abha.link_abha_to_patient(patient_id, abha_number, abha_address)
    return result


@app.get("/abdm/abha/verify/{abha_number}")
async def verify_abha(
    abha_number: str,
    otp: str | None = None,
    _: StaffActor = Depends(
        require_roles(StaffRole.RECEPTION, StaffRole.ADMIN, StaffRole.MAIN_DOC, StaffRole.NURSE)
    ),
):
    """Verify ABHA ownership."""
    service = get_abdm_service()
    async with service as svc:
        result = await svc.abha.verify_abha(abha_number, otp)
    return result


@app.get("/abdm/abha/profile/{abha_number}")
async def get_abha_profile(
    abha_number: str,
    _: StaffActor = Depends(
        require_roles(StaffRole.RECEPTION, StaffRole.ADMIN, StaffRole.MAIN_DOC, StaffRole.NURSE, StaffRole.PHARMACIST)
    ),
):
    """Get ABHA profile by health ID number."""
    service = get_abdm_service()
    async with service as svc:
        profile = await svc.abha.get_abha_profile(abha_number)
    if not profile:
        raise HTTPException(status_code=404, detail="ABHA profile not found")
    return {"abha_profile": profile.model_dump()}


@app.post("/abdm/consent/request")
async def request_consent(
    payload: ConsentRequest,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST)
    ),
):
    """Request consent from patient for health data sharing."""
    service = get_abdm_service()
    async with service as svc:
        artefact = await svc.consent.request_consent(payload)
    return {"consent_artefact": artefact.model_dump()}


@app.post("/abdm/consent/grant/{consent_id}")
async def grant_consent(
    consent_id: str,
    patient_signature: str,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST)
    ),
):
    """Grant consent (patient approval)."""
    service = get_abdm_service()
    async with service as svc:
        artefact = await svc.consent.grant_consent(consent_id, patient_signature)
    return {"consent_artefact": artefact.model_dump()}


@app.post("/abdm/consent/revoke/{consent_id}")
async def revoke_consent(
    consent_id: str,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST)
    ),
):
    """Revoke consent."""
    service = get_abdm_service()
    async with service as svc:
        artefact = await svc.consent.revoke_consent(consent_id)
    return {"consent_artefact": artefact.model_dump()}


@app.get("/abdm/consent/status/{consent_id}")
async def get_consent_status(
    consent_id: str,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST, StaffRole.NURSE)
    ),
):
    """Get consent artefact status."""
    service = get_abdm_service()
    async with service as svc:
        artefact = await svc.consent.get_consent_status(consent_id)
    if not artefact:
        raise HTTPException(status_code=404, detail="Consent not found")
    return {"consent_artefact": artefact.model_dump()}


@app.get("/abdm/consent/patient/{patient_id}")
async def list_patient_consents(
    patient_id: str,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST, StaffRole.NURSE)
    ),
):
    """List all consents for a patient."""
    service = get_abdm_service()
    async with service as svc:
        consents = await svc.consent.list_patient_consents(patient_id)
    return {"consents": [c.model_dump() for c in consents]}


@app.post("/abdm/locker/upload")
async def upload_health_record(
    payload: HealthRecord,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST)
    ),
):
    """Upload health record to patient's health locker."""
    service = get_abdm_service()
    async with service as svc:
        result = await svc.locker.upload_record(payload)
    return result


@app.get("/abdm/locker/record/{record_id}")
async def get_health_record(
    record_id: str,
    patient_id: str,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST, StaffRole.NURSE)
    ),
):
    """Get health record from locker."""
    service = get_abdm_service()
    async with service as svc:
        record = await svc.locker.get_record(record_id, patient_id)
    if not record:
        raise HTTPException(status_code=404, detail="Record not found")
    return {"record": record.model_dump()}


@app.get("/abdm/locker/patient/{patient_id}")
async def list_patient_records(
    patient_id: str,
    record_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST, StaffRole.NURSE)
    ),
):
    """List health records for a patient."""
    service = get_abdm_service()
    async with service as svc:
        records = await svc.locker.list_patient_records(patient_id, record_type, limit, offset)
    return {"records": [r.model_dump() for r in records]}


@app.post("/abdm/locker/share/{record_id}")
async def share_health_record(
    record_id: str,
    patient_id: str,
    hiu_id: str,
    consent_id: str,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST)
    ),
):
    """Share health record with HIU via consent."""
    service = get_abdm_service()
    async with service as svc:
        result = await svc.locker.share_record(record_id, patient_id, hiu_id, consent_id)
    return result


@app.post("/abdm/gateway/search")
async def gateway_search_records(
    abha_number: str,
    hip_id: str,
    consent_id: str,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST)
    ),
):
    """Search for patient records across HIPS via Gateway."""
    service = get_abdm_service()
    async with service as svc:
        records = await svc.gateway.search_patient_records(abha_number, hip_id, consent_id)
    return {"records": records}


@app.post("/abdm/gateway/transfer")
async def gateway_transfer_records(
    hip_id: str,
    hiu_id: str,
    consent_id: str,
    record_ids: list[str],
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST)
    ),
):
    """Transfer records from HIP to HIU via Gateway."""
    service = get_abdm_service()
    async with service as svc:
        result = await svc.gateway.transfer_records(hip_id, hiu_id, consent_id, record_ids)
    return result


@app.post("/abdm/prescription/push-to-locker/{prescription_id}")
async def push_prescription_to_locker(
    prescription_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN)
    ),
):
    """
    Push signed prescription to patient's health locker as FHIR bundle.
    """
    # Get prescription with related data
    rx = (await db.execute(
        select(Prescription)
        .options(selectinload(Prescription.items))
        .where(Prescription.id == prescription_id)
    )).scalar_one_or_none()
    if rx is None:
        raise HTTPException(status_code=404, detail="Prescription not found")

    # Get patient and visit
    visit = (await db.execute(select(OPDVisit).where(OPDVisit.id == rx.visit_id))).scalar_one_or_none()
    patient = (await db.execute(select(Patient).where(Patient.id == rx.patient_id))).scalar_one_or_none()
    doctor = (await db.execute(select(StaffAccount).where(StaffAccount.id == rx.doctor_id))).scalar_one_or_none()

    if not patient or not patient.abha_number:
        raise HTTPException(status_code=400, detail="Patient does not have ABHA linked")

    # Prepare prescription data
    prescription_data = {
        "prescription_id": str(rx.id),
        "patient": {
            "id": str(patient.id),
            "full_name": patient.full_name,
            "gender": patient.gender,
            "dob": patient.dob.isoformat() if patient.dob else None,
            "mobile_number": patient.mobile_number,
            "uhid": patient.uhid,
            "abha_number": patient.abha_number,
        },
        "doctor": {
            "id": str(doctor.id) if doctor else "unknown",
            "full_name": doctor.full_name if doctor else "Unknown Doctor",
            "username": doctor.username if doctor else "unknown",
        },
        "visit": {
            "id": str(visit.id) if visit else "unknown",
            "clinic_id": visit.clinic_id if visit else "unknown",
            "visit_date": visit.visit_date.isoformat() if visit else datetime.now(timezone.utc).isoformat(),
        },
        "diagnosis": {
            "icd10": rx.diagnosis_icd10,
            "text": rx.diagnosis_text,
        },
        "items": [
            {
                "salt_composition": it.salt_composition,
                "dosage_strength": it.dosage_strength,
                "frequency_en": it.frequency_en,
                "duration_days": it.duration_days,
                "snomed_code": "",  # Would be populated from terminology service
            }
            for it in rx.items
        ],
        "clinic_id": visit.clinic_id if visit else "CLINIC-01",
    }

    # Push to locker
    service = get_abdm_service()
    async with service as svc:
        result = await svc.push_prescription_to_locker(prescription_data, patient.abha_number)

    return result


@app.get("/abdm/prescription/fhir-bundle/{prescription_id}")
async def get_prescription_fhir_bundle(
    prescription_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.ADMIN, StaffRole.PHARMACIST, StaffRole.NURSE)
    ),
):
    """Get FHIR R4 Bundle for a signed prescription."""
    # Get prescription with related data
    rx = (await db.execute(
        select(Prescription)
        .options(selectinload(Prescription.items))
        .where(Prescription.id == prescription_id)
    )).scalar_one_or_none()
    if rx is None:
        raise HTTPException(status_code=404, detail="Prescription not found")

    # Get patient and visit
    visit = (await db.execute(select(OPDVisit).where(OPDVisit.id == rx.visit_id))).scalar_one_or_none()
    patient = (await db.execute(select(Patient).where(Patient.id == rx.patient_id))).scalar_one_or_none()
    doctor = (await db.execute(select(StaffAccount).where(StaffAccount.id == rx.doctor_id))).scalar_one_or_none()

    # Prepare prescription data
    prescription_data = {
        "prescription_id": str(rx.id),
        "patient": {
            "id": str(patient.id) if patient else "unknown",
            "full_name": patient.full_name if patient else "Unknown",
            "gender": patient.gender if patient else "unknown",
            "dob": patient.dob.isoformat() if patient and patient.dob else None,
            "mobile_number": patient.mobile_number if patient else "",
            "uhid": patient.uhid if patient else "",
            "abha_number": patient.abha_number if patient else "",
        },
        "doctor": {
            "id": str(doctor.id) if doctor else "unknown",
            "full_name": doctor.full_name if doctor else "Unknown Doctor",
            "username": doctor.username if doctor else "unknown",
        },
        "visit": {
            "id": str(visit.id) if visit else "unknown",
            "clinic_id": visit.clinic_id if visit else "unknown",
            "visit_date": visit.visit_date.isoformat() if visit else datetime.now(timezone.utc).isoformat(),
        },
        "diagnosis": {
            "icd10": rx.diagnosis_icd10,
            "text": rx.diagnosis_text,
        },
        "items": [
            {
                "salt_composition": it.salt_composition,
                "dosage_strength": it.dosage_strength,
                "frequency_en": it.frequency_en,
                "duration_days": it.duration_days,
                "snomed_code": "",
            }
            for it in rx.items
        ],
        "clinic_id": visit.clinic_id if visit else "CLINIC-01",
    }

    service = get_abdm_service()
    async with service as svc:
        bundle = await svc.create_prescription_fhir_bundle(prescription_data)

    return bundle


@app.post("/abdm/patient/onboard")
async def onboard_patient_with_abha(
    name: str,
    gender: str,
    mobile: str,
    year_of_birth: int | None = None,
    aadhaar: str | None = None,
    _: StaffActor = Depends(
        require_roles(StaffRole.RECEPTION, StaffRole.ADMIN, StaffRole.MAIN_DOC)
    ),
):
    """
    Complete patient onboarding with ABHA creation and linking.
    Returns patient data ready for database insertion.
    """
    service = get_abdm_service()
    async with service as svc:
        result = await svc.onboard_patient_with_abha(name, gender, mobile, year_of_birth, aadhaar)
    return result


@app.get("/abdm/validate-abha/{abha_number}")
async def validate_abha_number(
    abha_number: str,
    _: StaffActor = Depends(
        require_roles(StaffRole.RECEPTION, StaffRole.ADMIN, StaffRole.MAIN_DOC, StaffRole.NURSE)
    ),
):
    """Validate ABHA number using Luhn algorithm."""
    service = get_abdm_service()
    # Use the ABHA manager directly for validation
    valid = service.abha.validate_abha_number(abha_number)
    return {
        "abha_number": abha_number,
        "valid": valid,
        "message": "Valid ABHA number" if valid else "Invalid ABHA number (failed Luhn check)",
    }


@app.get("/prescriptions/{prescription_id}/split-order")
async def compare_saved_prescription_split_order(
    prescription_id: uuid.UUID,
    local_bridge_days: int = 2,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION)
    ),
):
    from app.price_comparator import SplitOrderRequest, BasketQueryItem, compare_split_order_prices

    rx = (await db.execute(select(Prescription).where(Prescription.id == prescription_id))).scalar_one_or_none()
    if rx is None:
        raise HTTPException(status_code=404, detail="Prescription not found")

    items = (
        await db.execute(select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id))
    ).scalars().all()

    if not items:
        raise HTTPException(status_code=400, detail="Prescription has no medication items")

    query_items = [
        BasketQueryItem(
            salt_composition=it.salt_composition,
            dosage_strength=it.dosage_strength,
            quantity_units=max(1, it.duration_days),
            prescribed_days=it.duration_days,
            frequency_en=it.frequency_en,
        )
        for it in items
    ]
    comparison = compare_split_order_prices(SplitOrderRequest(items=query_items, local_bridge_days=local_bridge_days))
    return {"prescription_id": str(rx.id), **comparison}


@app.get("/prescriptions/{prescription_id}/split-order-async")
async def compare_saved_prescription_split_order_async(
    prescription_id: uuid.UUID,
    local_bridge_days: int = 2,
    use_real_apis: bool = True,
    pincode: str | None = None,
    db: AsyncSession = Depends(get_db),
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION)
    ),
):
    """
    Async split-order optimization for saved prescription using real pharmacy APIs when available.
    """
    from app.price_comparator import SplitOrderRequest, BasketQueryItem, calculate_smart_split_order_async, RxLineInput
    from datetime import timezone

    rx = (await db.execute(select(Prescription).where(Prescription.id == prescription_id))).scalar_one_or_none()
    if rx is None:
        raise HTTPException(status_code=404, detail="Prescription not found")

    items = (
        await db.execute(select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id))
    ).scalars().all()

    if not items:
        raise HTTPException(status_code=400, detail="Prescription has no medication items")

    # Convert to RxLineInput for async split-order
    rx_items = []
    for it in items:
        rx_items.append(RxLineInput(
            salt_composition=it.salt_composition,
            brand_name=it.brand_name,
            dosage_strength=it.dosage_strength,
            frequency_en=it.frequency_en,
            duration_days=it.duration_days,
            schedule_class=it.schedule_class,
            confirmed_days=None,  # Use prescribed days
        ))

    result = await calculate_smart_split_order_async(
        items=rx_items,
        issued_at=rx.signed_at,
        local_bridge_days=local_bridge_days,
        pincode=pincode,
        use_real_apis=use_real_apis,
    )

    return {
        "prescription_id": str(rx.id),
        "items": [
            {
                "salt_composition": r.salt_composition,
                "dosage_strength": r.dosage_strength,
                "canonical_salt_key": r.canonical_salt_key,
                "total_required_units": r.total_required_units,
                "local_bridge_units": r.local_bridge_units,
                "online_units": r.online_units,
                "local_packs": r.local_packs,
                "online_packs": r.online_packs,
                "local_total_inr": r.local_total_inr,
                "online_total_inr": r.online_total_inr,
                "combined_total_inr": r.combined_total_inr,
                "best_local_platform": r.best_local_platform,
                "best_online_platform": r.best_online_platform,
                "savings_vs_local_only_inr": r.savings_vs_local_only,
                "savings_vs_online_only_inr": r.savings_vs_online_only,
            }
            for r in result.items
        ],
        "total_local_only_inr": result.total_local_only_inr,
        "total_online_only_inr": result.total_online_only_inr,
        "total_split_order_inr": result.total_split_order_inr,
        "total_savings_vs_local_only_inr": result.total_savings_vs_local_only,
        "total_savings_vs_online_only_inr": result.total_savings_vs_online_only,
        "recommended_strategy": result.recommended_strategy,
    }


from pydantic import BaseModel as _BaseModel


class RxReorderRequest(_BaseModel):
    confirmed_days: int | None = None
    target_clinic_id: str | None = None
    receipt_number: str | None = None
    fee_amount_inr: float = 0.0


async def _resolve_patient_by_keys(
    db: AsyncSession,
    *,
    abha_id: str | None = None,
    kyc_ref: str | None = None,
    mobile_number: str | None = None,
    uhid: str | None = None,
) -> tuple[Patient | None, str | None]:
    # 1. Primary lookup: ABHA / Aadhaar hash
    if abha_id and abha_id.strip():
        cleaned_abha = abha_id.strip()
        patient = (
            await db.execute(
                select(Patient).where(
                    (Patient.abha_number == cleaned_abha)
                    | (Patient.abha_address == cleaned_abha)
                )
            )
        ).scalar_one_or_none()
        if patient:
            return patient, "ABHA"

    if kyc_ref and kyc_ref.strip():
        token_hash = hash_identity_token(kyc_ref)
        if token_hash:
            patient = (
                await db.execute(
                    select(Patient).where(Patient.identity_token_hash == token_hash)
                )
            ).scalar_one_or_none()
            if patient:
                return patient, "IDENTITY_HASH"

    # 2. Secondary lookup: mobile number / UHID
    if mobile_number and mobile_number.strip():
        patient = (
            await db.execute(
                select(Patient)
                .where(Patient.mobile_number == mobile_number.strip())
                .order_by(Patient.created_at.desc())
            )
        ).scalars().first()
        if patient:
            return patient, "MOBILE_NUMBER"

    if uhid and uhid.strip():
        patient = (
            await db.execute(
                select(Patient)
                .where(Patient.uhid == uhid.strip())
                .order_by(Patient.created_at.desc())
            )
        ).scalars().first()
        if patient:
            return patient, "UHID"

    return None, None


# Dual-dependency: accept either staff or patient JWT
async def get_actor_or_patient(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Accept either staff or patient JWT."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization.split(" ")[1]
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=["HS256"])
        if payload.get("role") == "PATIENT":
            patient_id = uuid.UUID(payload.get("sub"))
            patient = (await db.execute(select(Patient).where(Patient.id == patient_id))).scalar_one_or_none()
            if not patient:
                raise HTTPException(status_code=404, detail="Patient not found")
            return {"type": "patient", "patient_id": patient_id, "clinic_id": payload.get("clinic_id")}
        else:
            # Staff actor - reuse existing logic
            staff_id = uuid.UUID(payload.get("staff_id"))
            staff = (await db.execute(select(StaffAccount).where(StaffAccount.id == staff_id))).scalar_one_or_none()
            if not staff or not staff.is_active:
                raise HTTPException(status_code=401, detail="Invalid staff session")
            return {"type": "staff", "staff_id": staff_id, "role": staff.role, "clinic_id": staff.clinic_id}
    except (jwt.PyJWTError, ValueError) as e:
        raise HTTPException(status_code=401, detail=f"Invalid token: {e}")


@app.get("/v3/patients/lookup")
async def v3_lookup_patient(
    abha_id: str | None = None,
    kyc_ref: str | None = None,
    mobile_number: str | None = None,
    uhid: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    patient, matched_by = await _resolve_patient_by_keys(
        db,
        abha_id=abha_id,
        kyc_ref=kyc_ref,
        mobile_number=mobile_number,
        uhid=uhid,
    )
    if patient is None:
        raise HTTPException(status_code=404, detail="No patient matched provided ABHA/identity or mobile/UHID keys")

    return {
        "matched_by": matched_by,
        "patient": {
            "patient_id": str(patient.id),
            "uhid": patient.uhid,
            "full_name": patient.full_name,
            "mobile_number": patient.mobile_number,
            "gender": patient.gender,
            "has_abha": bool(patient.abha_number or patient.abha_address),
            "has_kyc_hash": bool(patient.identity_token_hash),
        },
    }


@app.get("/v3/patients/{patient_id}/history")
async def v3_patient_history(
    patient_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: dict = Depends(get_actor_or_patient),
):
    # Verify access: staff can access any, patient can only access their own
    if actor["type"] == "patient" and actor["patient_id"] != patient_id:
        raise HTTPException(status_code=403, detail="Patients can only access their own history")

    patient = (
        await db.execute(select(Patient).where(Patient.id == patient_id))
    ).scalar_one_or_none()
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")

    visits = (
        await db.execute(
            select(OPDVisit)
            .where(OPDVisit.patient_id == patient.id)
            .order_by(OPDVisit.created_at.desc())
        )
    ).scalars().all()

    visit_records: list[dict] = []
    for v in visits:
        rx = (
            await db.execute(
                select(Prescription).where(Prescription.visit_id == v.id)
            )
        ).scalar_one_or_none()
        rx_payload = None
        if rx is not None:
            items = (
                await db.execute(
                    select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id)
                )
            ).scalars().all()
            _, within_6m = evaluate_six_month_validity(rx.signed_at)
            rx_payload = {
                "prescription_id": str(rx.id),
                "diagnosis_icd10": rx.diagnosis_icd10,
                "diagnosis_text": rx.diagnosis_text,
                "signed_at": rx.signed_at.isoformat(),
                "valid_until": rx.valid_until.isoformat(),
                "is_within_6m": within_6m,
                "items": [
                    {
                        "id": str(it.id),
                        "brand_name": it.brand_name,
                        "salt_composition": it.salt_composition,
                        "dosage_strength": it.dosage_strength,
                        "frequency_en": it.frequency_en,
                        "frequency_hi": it.frequency_hi,
                        "duration_days": it.duration_days,
                        "schedule_class": it.schedule_class,
                    }
                    for it in items
                ],
            }

        visit_records.append({
            "visit_id": str(v.id),
            "clinic_id": v.clinic_id,
            "visit_date": v.visit_date.isoformat(),
            "receipt_number": v.receipt_number,
            "fee_amount_inr": v.fee_amount_inr,
            "token_number": v.token_number,
            "status": v.status.value,
            "vitals": {
                "bp_systolic": v.bp_systolic,
                "bp_diastolic": v.bp_diastolic,
                "pulse_bpm": v.pulse_bpm,
                "spo2_percent": v.spo2_percent,
                "temp_fahrenheit": v.temp_fahrenheit,
                "weight_kg": v.weight_kg,
                "height_cm": v.height_cm,
                "bmi": v.bmi,
            },
            "workup": {
                "chief_complaint": v.chief_complaint,
                "workup_notes": v.workup_notes,
                "known_allergies": v.known_allergies,
            },
            "prescription": rx_payload,
            "created_at": v.created_at.isoformat(),
        })

    current_visit = visit_records[0] if visit_records else None
    past_visits = visit_records[1:] if len(visit_records) > 1 else []

    return {
        "patient": {
            "patient_id": str(patient.id),
            "uhid": patient.uhid,
            "full_name": patient.full_name,
            "mobile_number": patient.mobile_number,
            "gender": patient.gender,
            "has_abha": bool(patient.abha_number or patient.abha_address),
            "has_kyc_hash": bool(patient.identity_token_hash),
        },
        "current_visit": current_visit,
        "past_visits": past_visits,
    }


@app.get("/v3/patients/{patient_id}/history-full")
async def v3_patient_history_full(
    patient_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: dict = Depends(get_actor_or_patient),
):
    """Full patient history: ALL visits, ALL receipts, ALL prescriptions (no 6-month limit)."""
    # Verify access: staff can access any, patient can only access their own
    if actor["type"] == "patient" and actor["patient_id"] != patient_id:
        raise HTTPException(status_code=403, detail="Patients can only access their own history")

    patient = (
        await db.execute(select(Patient).where(Patient.id == patient_id))
    ).scalar_one_or_none()
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")

    visits = (
        await db.execute(
            select(OPDVisit)
            .where(OPDVisit.patient_id == patient.id)
            .order_by(OPDVisit.created_at.desc())
        )
    ).scalars().all()

    visit_records: list[dict] = []
    for v in visits:
        rx = (
            await db.execute(
                select(Prescription).where(Prescription.visit_id == v.id)
            )
        ).scalar_one_or_none()
        rx_payload = None
        if rx is not None:
            items = (
                await db.execute(
                    select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id)
                )
            ).scalars().all()
            _, within_6m = evaluate_six_month_validity(rx.signed_at)
            rx_payload = {
                "prescription_id": str(rx.id),
                "diagnosis_icd10": rx.diagnosis_icd10,
                "diagnosis_text": rx.diagnosis_text,
                "signed_at": rx.signed_at.isoformat(),
                "valid_until": rx.valid_until.isoformat(),
                "is_within_6m": within_6m,
                "items": [
                    {
                        "id": str(it.id),
                        "brand_name": it.brand_name,
                        "salt_composition": it.salt_composition,
                        "dosage_strength": it.dosage_strength,
                        "frequency_en": it.frequency_en,
                        "frequency_hi": it.frequency_hi,
                        "duration_days": it.duration_days,
                        "schedule_class": it.schedule_class,
                    }
                    for it in items
                ],
            }

        visit_records.append({
            "visit_id": str(v.id),
            "clinic_id": v.clinic_id,
            "visit_date": v.visit_date.isoformat(),
            "receipt_number": v.receipt_number,
            "fee_amount_inr": v.fee_amount_inr,
            "token_number": v.token_number,
            "status": v.status.value,
            "vitals": {
                "bp_systolic": v.bp_systolic,
                "bp_diastolic": v.bp_diastolic,
                "pulse_bpm": v.pulse_bpm,
                "spo2_percent": v.spo2_percent,
                "temp_fahrenheit": v.temp_fahrenheit,
                "weight_kg": v.weight_kg,
                "height_cm": v.height_cm,
                "bmi": v.bmi,
            },
            "workup": {
                "chief_complaint": v.chief_complaint,
                "workup_notes": v.workup_notes,
                "known_allergies": v.known_allergies,
            },
            "prescription": rx_payload,
            "created_at": v.created_at.isoformat(),
        })

    return {
        "patient": {
            "patient_id": str(patient.id),
            "uhid": patient.uhid,
            "full_name": patient.full_name,
            "mobile_number": patient.mobile_number,
            "gender": patient.gender,
            "has_abha": bool(patient.abha_number or patient.abha_address),
            "has_kyc_hash": bool(patient.identity_token_hash),
        },
        "total_visits": len(visit_records),
        "visits": visit_records,
    }


@app.get("/v3/patients/{patient_id}/receipts")
async def v3_patient_receipts(
    patient_id: uuid.UUID,
    limit: int = 50,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
    actor: dict = Depends(get_actor_or_patient),
):
    """Paginated receipt list for a patient."""
    # Verify access: staff can access any, patient can only access their own
    if actor["type"] == "patient" and actor["patient_id"] != patient_id:
        raise HTTPException(status_code=403, detail="Patients can only access their own receipts")

    patient = (
        await db.execute(select(Patient).where(Patient.id == patient_id))
    ).scalar_one_or_none()
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")

    visits = (
        await db.execute(
            select(OPDVisit)
            .where(OPDVisit.patient_id == patient.id)
            .order_by(OPDVisit.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()

    receipts = [
        {
            "visit_id": str(v.id),
            "clinic_id": v.clinic_id,
            "visit_date": v.visit_date.isoformat(),
            "receipt_number": v.receipt_number,
            "fee_amount_inr": v.fee_amount_inr,
            "status": v.status.value,
            "created_at": v.created_at.isoformat(),
        }
        for v in visits
    ]

    total_count = (
        await db.execute(
            select(func.count()).select_from(OPDVisit).where(OPDVisit.patient_id == patient.id)
        )
    ).scalar_one()

    return {
        "patient_id": str(patient.id),
        "patient_name": patient.full_name,
        "total_receipts": total_count,
        "limit": limit,
        "offset": offset,
        "receipts": receipts,
    }


@app.post("/v3/patients/{patient_id}/export-pdfs")
async def v3_patient_export_pdfs(
    patient_id: uuid.UUID,
    visit_ids: list[uuid.UUID] | None = None,
    db: AsyncSession = Depends(get_db),
    actor: dict = Depends(get_actor_or_patient),
):
    """
    Batch PDF export for patient visits.
    Returns a ZIP file containing visit summary PDFs.
    """
    # Verify access: staff can access any, patient can only access their own
    if actor["type"] == "patient" and actor["patient_id"] != patient_id:
        raise HTTPException(status_code=403, detail="Patients can only export their own visit PDFs")

    import io
    import zipfile
    from fastapi.responses import StreamingResponse

    patient = (
        await db.execute(select(Patient).where(Patient.id == patient_id))
    ).scalar_one_or_none()
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")

    # Build query for visits
    query = select(OPDVisit).where(OPDVisit.patient_id == patient.id)
    if visit_ids:
        query = query.where(OPDVisit.id.in_(visit_ids))
    query = query.order_by(OPDVisit.created_at.desc())

    visits = (await db.execute(query)).scalars().all()

    if not visits:
        raise HTTPException(status_code=404, detail="No visits found for export")

    # Generate PDF for each visit
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for visit in visits:
            # Fetch prescription if exists
            rx = (
                await db.execute(
                    select(Prescription).where(Prescription.visit_id == visit.id)
                )
            ).scalar_one_or_none()

            rx_items = []
            rx_diagnosis = ""
            rx_signed_at = ""
            if rx:
                items = (
                    await db.execute(
                        select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id)
                    )
                ).scalars().all()
                rx_items = [
                    {
                        "salt_composition": it.salt_composition,
                        "brand_name": it.brand_name,
                        "dosage_strength": it.dosage_strength,
                        "frequency_en": it.frequency_en,
                        "frequency_hi": it.frequency_hi,
                        "duration_days": it.duration_days,
                        "schedule_class": it.schedule_class,
                    }
                    for it in items
                ]
                rx_diagnosis = rx.diagnosis_text
                rx_signed_at = rx.signed_at.isoformat()

            # Generate HTML for PDF
            html = generate_visit_summary_html(
                patient=patient,
                visit=visit,
                rx_items=rx_items,
                rx_diagnosis=rx_diagnosis,
                rx_signed_at=rx_signed_at,
            )

            # Convert HTML to PDF using weasyprint or similar
            # For now, store HTML in zip (can be converted to PDF client-side or via service)
            filename = f"visit_{visit.visit_date}_{visit.receipt_number}.html"
            zip_file.writestr(filename, html)

    zip_buffer.seek(0)
    return StreamingResponse(
        io.BytesIO(zip_buffer.getvalue()),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="patient_{patient.uhid}_visits.zip"'},
    )


# =====================================================================
# Patient Portal Authentication
# =====================================================================

class PatientActor(BaseModel):
    patient_id: uuid.UUID
    clinic_id: str | None = None


async def get_patient_actor(
    authorization: str = Depends(lambda x: x.headers.get("Authorization") if hasattr(x, "headers") else None),
    db: AsyncSession = Depends(get_db),
) -> PatientActor:
    """Extract and verify patient JWT from Authorization header."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization.split(" ")[1]
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=["HS256"])
        if payload.get("role") != "PATIENT":
            raise HTTPException(status_code=403, detail="Patient access required")
        patient_id = uuid.UUID(payload.get("sub"))
        clinic_id = payload.get("clinic_id")
    except (jwt.PyJWTError, ValueError) as e:
        raise HTTPException(status_code=401, detail=f"Invalid token: {e}")
    patient = (await db.execute(select(Patient).where(Patient.id == patient_id))).scalar_one_or_none()
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    return PatientActor(patient_id=patient_id, clinic_id=clinic_id)


class PortalLoginRequest(BaseModel):
    login_id: str = Field(min_length=1, description="Portal login ID, UHID, or ABHA ID")
    passcode: str = Field(min_length=6, max_length=6, description="6-digit passcode")


class PortalLoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    patient_id: str
    patient_name: str
    clinic_id: str | None = None


@app.post("/v3/patient-portal/login", response_model=PortalLoginResponse)
async def patient_portal_login(
    payload: PortalLoginRequest,
    db: AsyncSession = Depends(get_db),
):
    """Authenticate patient with portal login ID and passcode (or UHID/ABHA ID)."""
    # Try to find patient by portal_login_id, uhid, or abha_number
    patient = None
    login_id = payload.login_id.strip()

    if login_id.startswith("PT-"):
        patient = (await db.execute(select(Patient).where(Patient.portal_login_id == login_id))).scalar_one_or_none()
    elif login_id.startswith("UHID-"):
        # UHID format: UHID-XXXXXXXX
        patient = (await db.execute(select(Patient).where(Patient.uhid == login_id))).scalar_one_or_none()
    elif login_id.startswith("ABHA-") or (login_id.count("-") == 3 and all(part.isdigit() for part in login_id.split("-"))):
        # ABHA ID format: 12-3456-7890-1234 (4 numeric groups separated by -)
        # Could also be ABHA address
        patient = (await db.execute(select(Patient).where(Patient.abha_number == login_id))).scalar_one_or_none()
        if not patient:
            patient = (await db.execute(select(Patient).where(Patient.abha_address == login_id))).scalar_one_or_none()
    else:
        # Try UHID as fallback
        patient = (await db.execute(select(Patient).where(Patient.uhid == login_id))).scalar_one_or_none()

    if not patient:
        raise HTTPException(status_code=401, detail="Invalid login ID or passcode")

    if not patient.portal_passcode_hash:
        raise HTTPException(status_code=401, detail="Patient portal not activated. Contact reception.")

    if not verify_portal_passcode(payload.passcode, patient.portal_passcode_hash):
        raise HTTPException(status_code=401, detail="Invalid login ID or passcode")

    # Create patient JWT (30 days expiry)
    token = create_patient_access_token(patient.id, patient.full_name)

    return PortalLoginResponse(
        access_token=token,
        patient_id=str(patient.id),
        patient_name=patient.full_name,
        clinic_id=None,
    )


def generate_visit_summary_html(
    patient: Patient,
    visit: OPDVisit,
    rx_items: list[dict],
    rx_diagnosis: str,
    rx_signed_at: str,
) -> str:
    """Generate HTML for a visit summary (can be printed to PDF)."""
    vitals = {
        "bp_systolic": visit.bp_systolic,
        "bp_diastolic": visit.bp_diastolic,
        "pulse_bpm": visit.pulse_bpm,
        "spo2_percent": visit.spo2_percent,
        "temp_fahrenheit": visit.temp_fahrenheit,
        "weight_kg": visit.weight_kg,
        "height_cm": visit.height_cm,
        "bmi": visit.bmi,
    }

    rx_html = ""
    if rx_items:
        rows = "".join(
            f"<tr><td>{it['brand_name']} ({it['salt_composition']})</td>"
            f"<td>{it['dosage_strength']}</td>"
            f"<td>{it['frequency_en']} / {it['frequency_hi']}</td>"
            f"<td>{it['duration_days']} days</td>"
            f"<td>{it['schedule_class']}</td></tr>"
            for it in rx_items
        )
        rx_html = f"""
        <h3>Prescription (Signed: {rx_signed_at})</h3>
        <p><strong>Diagnosis:</strong> {rx_diagnosis}</p>
        <table border="1" cellpadding="5" cellspacing="0" style="border-collapse: collapse; width: 100%; font-size: 12px;">
            <thead style="background: #f1f5f9;">
                <tr><th>Medicine</th><th>Strength</th><th>Frequency (EN/HI)</th><th>Duration</th><th>Schedule</th></tr>
            </thead>
            <tbody>{rows}</tbody>
        </table>
        """

    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <title>Visit Summary - {visit.receipt_number}</title>
        <style>
            body {{ font-family: system-ui, -apple-system, sans-serif; margin: 24px; color: #1e293b; line-height: 1.5; }}
            .header {{ border-bottom: 2px solid #334155; padding-bottom: 16px; margin-bottom: 24px; }}
            .clinic {{ font-size: 18px; font-weight: 700; color: #0f172a; margin: 0; }}
            .subtitle {{ font-size: 12px; color: #64748b; margin: 4px 0 0; }}
            .section {{ margin-bottom: 20px; }}
            .section-title {{ font-size: 13px; font-weight: 600; color: #334155; text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 8px; border-bottom: 1px solid #e2e8f0; padding-bottom: 4px; }}
            .row {{ display: flex; gap: 24px; margin-bottom: 8px; flex-wrap: wrap; }}
            .field {{ flex: 1; min-width: 180px; }}
            .label {{ font-size: 10px; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.5px; }}
            .value {{ font-size: 13px; font-weight: 500; }}
            .vitals-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 12px; }}
            .vital-item {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 8px 12px; }}
            .vital-label {{ font-size: 10px; color: #94a3b8; text-transform: uppercase; }}
            .vital-value {{ font-size: 14px; font-weight: 600; color: #0f172a; }}
            @media print {{ body {{ margin: 0; }} .no-print {{ display: none !important; }} }}
        </style>
    </head>
    <body>
        <div class="header">
            <h1 class="clinic">ArogyaSync OPD — Visit Summary</h1>
            <p class="subtitle">Receipt: {visit.receipt_number} | Token: {visit.token_number or "N/A"} | Status: {visit.status.value} | Date: {visit.visit_date}</p>
        </div>
        <div class="section">
            <div class="section-title">Patient Details</div>
            <div class="row">
                <div class="field"><div class="label">Name</div><div class="value">{patient.full_name}</div></div>
                <div class="field"><div class="label">UHID</div><div class="value">{patient.uhid}</div></div>
                <div class="field"><div class="label">Mobile</div><div class="value">{patient.mobile_number}</div></div>
                <div class="field"><div class="label">Gender</div><div class="value">{patient.gender}</div></div>
            </div>
        </div>
        <div class="section">
            <div class="section-title">Visit Info</div>
            <div class="row">
                <div class="field"><div class="label">Clinic</div><div class="value">{visit.clinic_id}</div></div>
                <div class="field"><div class="label">Visit Date</div><div class="value">{visit.visit_date}</div></div>
                <div class="field"><div class="label">Receipt</div><div class="value">{visit.receipt_number}</div></div>
                <div class="field"><div class="label">Fee</div><div class="value">₹{visit.fee_amount_inr:.2f}</div></div>
            </div>
        </div>
        <div class="section">
            <div class="section-title">Clinical Notes</div>
            <div class="field" style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 12px; font-size: 12px;">
                <div class="label">Chief Complaint</div>
                <div class="value" style="margin-top: 4px; font-weight: 400;">{visit.chief_complaint or "—"}</div>
            </div>
            <div class="field" style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 12px; font-size: 12px; margin-top: 8px;">
                <div class="label">Known Allergies</div>
                <div class="value" style="margin-top: 4px; font-weight: 400;">{visit.known_allergies or "None"}</div>
            </div>
        </div>
        <div class="section">
            <div class="section-title">Vitals</div>
            <div class="vitals-grid">
                <div class="vital-item"><div class="vital-label">BP Systolic</div><div class="vital-value">{vitals['bp_systolic'] or "—"} mmHg</div></div>
                <div class="vital-item"><div class="vital-label">BP Diastolic</div><div class="vital-value">{vitals['bp_diastolic'] or "—"} mmHg</div></div>
                <div class="vital-item"><div class="vital-label">Pulse</div><div class="vital-value">{vitals['pulse_bpm'] or "—"} bpm</div></div>
                <div class="vital-item"><div class="vital-label">SpO₂</div><div class="vital-value">{vitals['spo2_percent'] or "—"}%</div></div>
                <div class="vital-item"><div class="vital-label">Temperature</div><div class="vital-value">{vitals['temp_fahrenheit'] or "—"} °F</div></div>
                <div class="vital-item"><div class="vital-label">Weight</div><div class="vital-value">{vitals['weight_kg'] or "—"} kg</div></div>
                <div class="vital-item"><div class="vital-label">Height</div><div class="vital-value">{vitals['height_cm'] or "—"} cm</div></div>
                <div class="vital-item"><div class="vital-label">BMI</div><div class="vital-value">{vitals['bmi'] or "—"}</div></div>
            </div>
        </div>
        {rx_html}
        <div class="section no-print" style="margin-top: 32px; padding-top: 16px; border-top: 1px dashed #cbd5e1; font-size: 11px; color: #94a3b8; text-align: center;">
            Generated by ArogyaSync OPD — {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        </div>
    </body>
    </html>
    """
    return html


from sqlalchemy import func

@app.get("/v3/pharmacy/prescriptions-6m")
async def v3_pharmacy_prescriptions_6m(
    abha_id: str | None = None,
    kyc_ref: str | None = None,
    mobile_number: str | None = None,
    uhid: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    patient, matched_by = await _resolve_patient_by_keys(
        db,
        abha_id=abha_id,
        kyc_ref=kyc_ref,
        mobile_number=mobile_number,
        uhid=uhid,
    )
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found for provided lookup keys")

    cutoff = datetime.utcnow() - timedelta(days=180)
    rxs = (
        await db.execute(
            select(Prescription)
            .where(Prescription.patient_id == patient.id, Prescription.signed_at >= cutoff)
            .order_by(Prescription.signed_at.desc())
        )
    ).scalars().all()

    results = []
    for rx in rxs:
        items = (
            await db.execute(
                select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id)
            )
        ).scalars().all()
        valid_until, within_6m = evaluate_six_month_validity(rx.signed_at)
        results.append({
            "prescription_id": str(rx.id),
            "visit_id": str(rx.visit_id),
            "diagnosis_text": rx.diagnosis_text,
            "diagnosis_icd10": rx.diagnosis_icd10,
            "signed_at": rx.signed_at.isoformat(),
            "valid_until": valid_until.isoformat(),
            "is_within_6m": within_6m,
            "items": [
                {
                    "id": str(it.id),
                    "brand_name": it.brand_name,
                    "salt_composition": it.salt_composition,
                    "dosage_strength": it.dosage_strength,
                    "frequency_en": it.frequency_en,
                    "frequency_hi": it.frequency_hi,
                    "duration_days": it.duration_days,
                    "schedule_class": it.schedule_class,
                    "dispensed_count": it.dispensed_count,
                }
                for it in items
            ],
        })

    return {
        "matched_by": matched_by,
        "patient_id": str(patient.id),
        "patient_name": patient.full_name,
        "latest_prescription_id": results[0]["prescription_id"] if results else None,
        "prescriptions": results,
    }


@app.post("/v3/prescriptions/{prescription_id}/reorder")
async def v3_reorder_prescription(
    prescription_id: uuid.UUID,
    payload: RxReorderRequest,
    db: AsyncSession = Depends(get_db),
    actor: StaffActor = Depends(require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.RECEPTION)),
):
    rx = (
        await db.execute(select(Prescription).where(Prescription.id == prescription_id))
    ).scalar_one_or_none()
    if rx is None:
        raise HTTPException(status_code=404, detail="Prescription not found")

    _, within_6m = evaluate_six_month_validity(rx.signed_at)
    if not within_6m:
        raise HTTPException(
            status_code=400,
            detail="Prescription is older than 6 months (180 days) and cannot be reordered without a fresh consultation",
        )

    source_visit = (
        await db.execute(select(OPDVisit).where(OPDVisit.id == rx.visit_id))
    ).scalar_one_or_none()
    items = (
        await db.execute(
            select(PrescriptionItem).where(PrescriptionItem.prescription_id == rx.id)
        )
    ).scalars().all()

    clinic_id = payload.target_clinic_id or (source_visit.clinic_id if source_visit else "CLINIC-01")
    rcpt_no = payload.receipt_number or f"REORDER-{uuid.uuid4().hex[:8].upper()}"

    reorder_visit = OPDVisit(
        clinic_id=clinic_id,
        patient_id=rx.patient_id,
        receipt_number=rcpt_no,
        fee_amount_inr=payload.fee_amount_inr,
        status=VisitStatus.RX_SIGNED,
    )
    db.add(reorder_visit)
    await db.flush()

    now_dt = datetime.utcnow()
    new_rx = Prescription(
        visit_id=reorder_visit.id,
        patient_id=rx.patient_id,
        doctor_id=rx.doctor_id,
        diagnosis_icd10=rx.diagnosis_icd10,
        diagnosis_text=f"[6M Reorder] {rx.diagnosis_text}",
        fhir_bundle_json=rx.fhir_bundle_json,
        is_locked=True,
        signed_at=now_dt,
        valid_until=now_dt + timedelta(days=180),
    )
    db.add(new_rx)
    await db.flush()

    for it in items:
        db.add(
            PrescriptionItem(
                prescription_id=new_rx.id,
                brand_name=it.brand_name,
                salt_composition=it.salt_composition,
                dosage_strength=it.dosage_strength,
                frequency_en=it.frequency_en,
                frequency_hi=it.frequency_hi,
                duration_days=payload.confirmed_days or it.duration_days,
                schedule_class=it.schedule_class,
            )
        )

    price_summary = await compare_prescription_prices(
        items=[
            RxLineInput(
                salt_composition=i.salt_composition,
                brand_name=i.brand_name,
                dosage_strength=i.dosage_strength,
                frequency_en=i.frequency_en,
                duration_days=i.duration_days,
                schedule_class=i.schedule_class,
                confirmed_days=payload.confirmed_days,
            )
            for i in items
        ],
        issued_at=now_dt,
        confirmed_days_override=payload.confirmed_days,
    )

    await db.commit()
    return {
        "status": "REORDERED",
        "source_prescription_id": str(rx.id),
        "new_prescription_id": str(new_rx.id),
        "visit_id": str(reorder_visit.id),
        "receipt_number": rcpt_no,
        "confirmed_days": payload.confirmed_days,
        "price_comparison": {
            **price_summary,
            "valid_until": price_summary["valid_until"].isoformat(),
            "quotes": [q.__dict__ for q in price_summary["quotes"]],
        },
    }


# =====================================================================
# Phase 5: AI Intelligence — Prescription Parsing
# =====================================================================


class ParsePrescriptionRequest(BaseModel):
    raw_text: str = Field(..., min_length=1, description="Raw prescription text to parse")
    language: str = Field(default="en", description="Language: 'en', 'hi', or 'auto'")


@app.post("/v3/ai/parse-prescription", response_model=ParsePrescriptionResponse)
async def parse_prescription_endpoint(
    payload: ParsePrescriptionRequest,
    _: StaffActor = Depends(
        require_roles(StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.PHARMACIST, StaffRole.ADMIN)
    ),
):
    """
    Parse raw prescription text into structured medicine items using AI.

    Uses LLM (OpenAI/Gemini/NVIDIA) when API keys are configured,
    falls back to deterministic regex/clinical dictionary when offline.

    Requires role: MAIN_DOC, WORKUP_DOC, PHARMACIST, or ADMIN
    """
    return await parse_prescription_text(payload.raw_text, payload.language)


# =====================================================================
# WebSocket Endpoints for Real-Time Updates
# =====================================================================

@app.websocket("/ws/queue/{clinic_id}/patient")
async def websocket_patient_queue(websocket: WebSocket, clinic_id: str, patient_id: str | None = None):
    """Patient-facing WebSocket for live queue position updates.

    If patient_id is provided (as query param), filters queue to that patient's visits
    and includes queue position and currently serving token.
    """
    await manager.connect(websocket, clinic_id, "patient")
    try:
        # Send initial queue state
        from app.db import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            from app.models import OPDVisit, Patient
            from sqlalchemy import select
            today = datetime.now(timezone.utc).date()

            if patient_id:
                # Patient-specific queue: find patient and their visits for today
                patient_uuid = uuid.UUID(patient_id)
                patient = (await db.execute(select(Patient).where(Patient.id == patient_uuid))).scalar_one_or_none()
                if not patient:
                    await websocket.send_json({
                        "type": "error",
                        "message": "Patient not found",
                    })
                    return

                visits = (await db.execute(
                    select(OPDVisit)
                    .where(
                        OPDVisit.clinic_id == clinic_id,
                        OPDVisit.visit_date == today,
                        OPDVisit.patient_id == patient_uuid
                    )
                    .order_by(OPDVisit.token_number.asc().nulls_last())
                )).scalars().all()

                # Get all visits for queue position calculation
                all_visits = (await db.execute(
                    select(OPDVisit)
                    .where(OPDVisit.clinic_id == clinic_id, OPDVisit.visit_date == today)
                    .order_by(OPDVisit.token_number.asc().nulls_last())
                )).scalars().all()

                # Find currently serving token (first non-DISPENSED/CANCELLED)
                currently_serving = None
                for v in all_visits:
                    if v.status not in (VisitStatus.DISPENSED, VisitStatus.CANCELLED):
                        currently_serving = v.token_number
                        break

                queue_data = [
                    {
                        "visit_id": str(v.id),
                        "token_number": v.token_number,
                        "status": v.status.value,
                        "receipt_number": v.receipt_number,
                        "patient_name": patient.full_name,
                    }
                    for v in visits
                ]

                # Calculate queue position for each visit
                for q in queue_data:
                    if q["token_number"]:
                        position = sum(1 for v in all_visits if v.token_number and v.token_number <= q["token_number"] and v.status not in (VisitStatus.DISPENSED, VisitStatus.CANCELLED))
                        q["queue_position"] = position
                        q["queue_total"] = len([v for v in all_visits if v.status not in (VisitStatus.DISPENSED, VisitStatus.CANCELLED)])

                await websocket.send_json({
                    "type": "queue_state",
                    "clinic_id": clinic_id,
                    "data": queue_data,
                    "currently_serving_token": currently_serving,
                    "patient_name": patient.full_name,
                })
            else:
                # General queue view (existing behavior)
                visits = (await db.execute(
                    select(OPDVisit)
                    .where(OPDVisit.clinic_id == clinic_id, OPDVisit.visit_date == today)
                    .order_by(OPDVisit.token_number.asc().nulls_last())
                )).scalars().all()
                queue_data = [
                    {
                        "visit_id": str(v.id),
                        "token_number": v.token_number,
                        "status": v.status.value,
                        "receipt_number": v.receipt_number,
                        "patient_name": (await db.execute(
                            select(Patient.full_name).where(Patient.id == v.patient_id)
                        )).scalar_one_or_none() or "Unknown",
                    }
                    for v in visits
                ]
                await websocket.send_json({
                    "type": "queue_state",
                    "clinic_id": clinic_id,
                    "data": queue_data,
                })
        # Keep connection alive
        while True:
            await websocket.receive_text()  # Ping/pong or client messages
    except WebSocketDisconnect:
        manager.disconnect(websocket, clinic_id, "patient")
    except Exception:
        manager.disconnect(websocket, clinic_id, "patient")


@app.websocket("/ws/queue/{clinic_id}/staff")
async def websocket_staff_queue(websocket: WebSocket, clinic_id: str):
    """Staff-facing WebSocket for live queue management updates."""
    await manager.connect(websocket, clinic_id, "staff")
    try:
        # Send initial queue state with full details
        from app.db import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            from app.models import OPDVisit, Patient
            from sqlalchemy import select, join
            stmt = (
                select(OPDVisit, Patient.full_name, Patient.mobile_number, Patient.uhid)
                .join(Patient, OPDVisit.patient_id == Patient.id)
                .where(OPDVisit.clinic_id == clinic_id, OPDVisit.visit_date == datetime.now(timezone.utc).date())
                .order_by(OPDVisit.token_number.asc().nulls_last())
            )
            result = await db.execute(stmt)
            queue_data = [
                {
                    "visit_id": str(v.id),
                    "token_number": v.token_number,
                    "status": v.status.value,
                    "receipt_number": v.receipt_number,
                    "patient_name": name,
                    "mobile_number": mobile,
                    "uhid": uhid,
                    "vitals": {
                        "bp_systolic": v.bp_systolic,
                        "bp_diastolic": v.bp_diastolic,
                        "pulse_bpm": v.pulse_bpm,
                        "spo2_percent": v.spo2_percent,
                        "height_cm": v.height_cm,
                        "weight_kg": v.weight_kg,
                        "bmi": v.bmi,
                    },
                    "chief_complaint": v.chief_complaint,
                    "created_at": v.created_at.isoformat(),
                }
                for v, name, mobile, uhid in result
            ]
            await websocket.send_json({
                "type": "queue_state",
                "clinic_id": clinic_id,
                "data": queue_data,
            })
        # Keep connection alive
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket, clinic_id, "staff")
    except Exception:
        manager.disconnect(websocket, clinic_id, "staff")


@app.websocket("/ws/vitals/{clinic_id}/{visit_id}")
async def websocket_vitals_trend(websocket: WebSocket, clinic_id: str, visit_id: uuid.UUID):
    """WebSocket for real-time vitals trend updates for a specific visit."""
    await manager.connect(websocket, clinic_id, "staff")
    try:
        # Send initial vitals
        from app.db import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            from app.models import OPDVisit
            from sqlalchemy import select
            visit = (await db.execute(
                select(OPDVisit).where(OPDVisit.id == visit_id)
            )).scalar_one_or_none()
            if visit:
                await websocket.send_json({
                    "type": "vitals_state",
                    "visit_id": str(visit_id),
                    "data": {
                        "bp_systolic": visit.bp_systolic,
                        "bp_diastolic": visit.bp_diastolic,
                        "pulse_bpm": visit.pulse_bpm,
                        "spo2_percent": visit.spo2_percent,
                        "temp_fahrenheit": visit.temp_fahrenheit,
                        "height_cm": visit.height_cm,
                        "weight_kg": visit.weight_kg,
                        "bmi": visit.bmi,
                    },
                })
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket, clinic_id, "staff")
    except Exception:
        manager.disconnect(websocket, clinic_id, "staff")
