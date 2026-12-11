from datetime import datetime, timezone, timedelta
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models import OPDVisit, VisitStatus, Prescription, PrescriptionItem, DrugScheduleClass

ALLOWED_TRANSITIONS: dict[VisitStatus, set[VisitStatus]] = {
    VisitStatus.PAYMENT_PENDING: {VisitStatus.RECEIPT_GENERATED, VisitStatus.CANCELLED},
    VisitStatus.RECEIPT_GENERATED: {VisitStatus.VITALS_RECORDED, VisitStatus.CANCELLED},
    VisitStatus.VITALS_RECORDED: {VisitStatus.WORKUP_IN_PROGRESS, VisitStatus.READY_FOR_DOCTOR},
    VisitStatus.WORKUP_IN_PROGRESS: {VisitStatus.READY_FOR_DOCTOR},
    VisitStatus.READY_FOR_DOCTOR: {VisitStatus.IN_CONSULTATION},
    VisitStatus.IN_CONSULTATION: {VisitStatus.RX_SIGNED},
    VisitStatus.RX_SIGNED: {VisitStatus.DISPENSED},
    VisitStatus.DISPENSED: set(),
    VisitStatus.CANCELLED: set(),
}


def assert_valid_transition(current: VisitStatus, target: VisitStatus) -> None:
    if target not in ALLOWED_TRANSITIONS.get(current, set()):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Invalid OPD workflow transition: {current.value} -> {target.value}",
        )


async def record_vitals_and_assign_token(
    db: AsyncSession,
    visit: OPDVisit,
    vitals_payload: dict,
) -> OPDVisit:
    assert_valid_transition(visit.status, VisitStatus.VITALS_RECORDED)

    stmt = (
        select(OPDVisit.token_number)
        .where(
            OPDVisit.clinic_id == visit.clinic_id,
            OPDVisit.visit_date == visit.visit_date,
            OPDVisit.token_number.is_not(None),
        )
        .with_for_update()
    )
    existing_tokens = (await db.execute(stmt)).scalars().all()
    max_token = max(existing_tokens, default=0)
    visit.token_number = max_token + 1

    for field, value in vitals_payload.items():
        if hasattr(visit, field):
            setattr(visit, field, value)

    h = getattr(visit, "height_cm", None)
    w = getattr(visit, "weight_kg", None)
    if h is not None and w is not None and h > 0 and w > 0:
        visit.bmi = round(w / ((h / 100.0) ** 2), 1)

    visit.status = VisitStatus.VITALS_RECORDED
    await db.flush()
    return visit


def evaluate_pharmacy_reorder_eligibility(
    rx: Prescription, item: PrescriptionItem, now: datetime | None = None
) -> dict:
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    within_six_months = now <= (rx.signed_at + timedelta(days=180))

    if not within_six_months:
        return {"eligible": False, "reason": "EXPIRED_6_MONTH_WINDOW"}

    if item.schedule_class in {DrugScheduleClass.SCHEDULE_H1, DrugScheduleClass.SCHEDULE_X}:
        if item.dispensed_count >= 1:
            return {
                "eligible": False,
                "reason": f"REGULATORY_LOCK_{item.schedule_class.value}_SINGLE_DISPENSE_ONLY",
            }

    # Calculate total prescribed units for this item
    daily_freq = _estimate_daily_frequency(item.frequency_en)
    total_prescribed_units = item.duration_days * max(1, daily_freq)

    # Check if all prescribed units have been dispensed
    if item.dispensed_count >= total_prescribed_units:
        return {"eligible": False, "reason": "PRESCRIPTION_FULLY_DISPENSED"}

    # For refill tracking: if max_refills_allowed > 0, track refill cycles separately
    # But within a single prescription, allow dispensing up to total_prescribed_units
    # regardless of how many dispense events occur
    remaining_units = total_prescribed_units - item.dispensed_count

    return {
        "eligible": True,
        "remaining_dispenses": remaining_units,  # Now represents remaining units, not events
        "valid_until": rx.valid_until.isoformat(),
        "total_prescribed_units": total_prescribed_units,
        "dispensed_count": item.dispensed_count,
    }


def _estimate_daily_frequency(frequency_en: str) -> int:
    """Estimate daily frequency from English frequency string."""
    freq_lower = frequency_en.lower()
    if "once" in freq_lower or "od" in freq_lower or "1-0-0" in freq_lower:
        return 1
    elif "twice" in freq_lower or "bd" in freq_lower or "1-0-1" in freq_lower or "0-1-0" in freq_lower:
        return 2
    elif "thrice" in freq_lower or "tds" in freq_lower or "1-1-1" in freq_lower:
        return 3
    elif "four" in freq_lower or "qid" in freq_lower:
        return 4
    return 1
