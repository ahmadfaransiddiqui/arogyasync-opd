from app.price_comparator import BasketCompareRequest, compare_basket_prices
import hashlib
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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
)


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


def hash_identity_token(raw_token: str | None) -> str | None:
    if not raw_token:
        return None
    salted = f"{settings.identity_hash_salt}:{raw_token.strip()}".encode("utf-8")
    return hashlib.sha256(salted).hexdigest()


class ReceptionVisitCreate(BaseModel):
    clinic_id: str = Field(min_length=1, max_length=36)
    uhid: str = Field(min_length=1, max_length=32)
    full_name: str = Field(min_length=1, max_length=120)
    mobile_number: str = Field(min_length=8, max_length=15)
    gender: str = Field(min_length=1, max_length=16)
    abha_number: str | None = None
    abha_address: str | None = None
    optional_kyc_ref: str | None = None
    receipt_number: str = Field(min_length=1, max_length=40)
    fee_amount_inr: float = Field(ge=0)
    consent_granted: bool = True


class VitalsInput(BaseModel):
    bp_systolic: int | None = None
    bp_diastolic: int | None = None
    pulse_bpm: int | None = None
    spo2_percent: int | None = None
    temp_fahrenheit: float | None = None
    weight_kg: float | None = None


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
    stmt = select(Patient).where(Patient.uhid == payload.uhid)
    patient = (await db.execute(stmt)).scalar_one_or_none()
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

    consent = PatientConsent(
        patient_id=patient.id,
        purpose="OPD_CONSULTATION_AND_PHARMACY_LOOKUP",
        granted=payload.consent_granted,
        captured_by_staff_id=actor.staff_id,
    )
    db.add(consent)

    visit = OPDVisit(
        clinic_id=payload.clinic_id,
        patient_id=patient.id,
        receipt_number=payload.receipt_number,
        fee_amount_inr=payload.fee_amount_inr,
        status=VisitStatus.RECEIPT_GENERATED,
    )
    db.add(visit)
    await db.commit()
    await db.refresh(visit)
    return {"visit_id": str(visit.id), "receipt_number": visit.receipt_number, "status": visit.status.value}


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
    return {"visit_id": str(visit.id), "status": visit.status.value}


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
    return {"prescription_id": str(rx.id), "valid_until": rx.valid_until.isoformat(), "status": visit.status.value}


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
    return {"item_id": str(item.id), "dispensed_count": item.dispensed_count, "visit_status": visit.status.value}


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
    return {
        "clinic_id": clinic_id,
        "date": date.today().isoformat(),
        "queue": [
            {
                "visit_id": str(v.id),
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


@app.post("/pharmacy/basket-compare")
async def pharmacy_basket_compare(
    payload: BasketCompareRequest,
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION)
    ),
):
    from app.price_comparator import compare_basket_prices

    return compare_basket_prices(payload)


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
