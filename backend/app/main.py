from sqlalchemy.orm import selectinload
from app.price_comparator import BasketCompareRequest, compare_basket_prices, SplitOrderRequest, evaluate_six_month_validity
import hashlib
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone, timedelta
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


@app.post("/pharmacy/basket-split-order")
async def pharmacy_basket_split_order(
    payload: SplitOrderRequest,
    _: StaffActor = Depends(
        require_roles(StaffRole.PHARMACIST, StaffRole.MAIN_DOC, StaffRole.WORKUP_DOC, StaffRole.RECEPTION)
    ),
):
    from app.price_comparator import compare_split_order_prices

    return compare_split_order_prices(payload)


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
):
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
