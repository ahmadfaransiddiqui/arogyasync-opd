import enum
import uuid
from datetime import datetime, date
from sqlalchemy import (
    String, Integer, Float, Boolean, DateTime, Date, Text, ForeignKey,
    Enum as SQLEnum, UniqueConstraint, Index
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class StaffRole(str, enum.Enum):
    RECEPTION = "RECEPTION"
    NURSE = "NURSE"
    WORKUP_DOC = "WORKUP_DOC"
    MAIN_DOC = "MAIN_DOC"
    PHARMACIST = "PHARMACIST"
    ADMIN = "ADMIN"


class VisitStatus(str, enum.Enum):
    PAYMENT_PENDING = "PAYMENT_PENDING"
    RECEIPT_GENERATED = "RECEIPT_GENERATED"
    VITALS_RECORDED = "VITALS_RECORDED"
    WORKUP_IN_PROGRESS = "WORKUP_IN_PROGRESS"
    READY_FOR_DOCTOR = "READY_FOR_DOCTOR"
    IN_CONSULTATION = "IN_CONSULTATION"
    RX_SIGNED = "RX_SIGNED"
    DISPENSED = "DISPENSED"
    CANCELLED = "CANCELLED"


class DrugScheduleClass(str, enum.Enum):
    OTC = "OTC"
    SCHEDULE_H = "SCHEDULE_H"
    SCHEDULE_H1 = "SCHEDULE_H1"
    SCHEDULE_X = "SCHEDULE_X"


class Patient(Base):
    __tablename__ = "patients"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    uhid: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(120))
    mobile_number: Mapped[str] = mapped_column(String(15), index=True)
    abha_number: Mapped[str | None] = mapped_column(String(20), unique=True, nullable=True, index=True)
    abha_address: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)
    identity_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    gender: Mapped[str] = mapped_column(String(16))
    dob: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    # Patient Portal credentials (generated on receipt creation)
    portal_login_id: Mapped[str | None] = mapped_column(String(32), unique=True, index=True, nullable=True)
    portal_passcode_hash: Mapped[str | None] = mapped_column(String(256), nullable=True)


class PatientConsent(Base):
    __tablename__ = "patient_consents"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    purpose: Mapped[str] = mapped_column(String(120))
    granted: Mapped[bool] = mapped_column(Boolean, default=True)
    captured_by_staff_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class OPDVisit(Base):
    __tablename__ = "opd_visits"
    __table_args__ = (
        UniqueConstraint("clinic_id", "visit_date", "token_number", name="uq_daily_clinic_token"),
        Index("ix_visit_queue_status", "clinic_id", "visit_date", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[str] = mapped_column(String(36), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    visit_date: Mapped[date] = mapped_column(Date, default=date.today)
    receipt_number: Mapped[str] = mapped_column(String(40), unique=True)
    fee_amount_inr: Mapped[float] = mapped_column(Float, default=0.0)
    token_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[VisitStatus] = mapped_column(SQLEnum(VisitStatus), default=VisitStatus.RECEIPT_GENERATED)

    bp_systolic: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bp_diastolic: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pulse_bpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    spo2_percent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    temp_fahrenheit: Mapped[float | None] = mapped_column(Float, nullable=True)
    height_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    bmi: Mapped[float | None] = mapped_column(Float, nullable=True)

    chief_complaint: Mapped[str | None] = mapped_column(Text, nullable=True)
    workup_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    known_allergies: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    prescription: Mapped["Prescription | None"] = relationship(back_populates="visit", uselist=False)


class Prescription(Base):
    __tablename__ = "prescriptions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    visit_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("opd_visits.id"), unique=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    doctor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    diagnosis_icd10: Mapped[str | None] = mapped_column(String(32), nullable=True)
    diagnosis_text: Mapped[str] = mapped_column(Text)
    fhir_bundle_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    is_locked: Mapped[bool] = mapped_column(Boolean, default=True)
    signed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    valid_until: Mapped[datetime] = mapped_column(DateTime)

    visit: Mapped["OPDVisit"] = relationship(back_populates="prescription")
    items: Mapped[list["PrescriptionItem"]] = relationship(back_populates="prescription", cascade="all, delete-orphan")


class PrescriptionItem(Base):
    __tablename__ = "prescription_items"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    prescription_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prescriptions.id"), index=True)
    salt_composition: Mapped[str] = mapped_column(String(160), index=True)
    brand_name: Mapped[str] = mapped_column(String(120))
    dosage_strength: Mapped[str] = mapped_column(String(60))
    frequency_en: Mapped[str] = mapped_column(String(80))
    frequency_hi: Mapped[str] = mapped_column(String(120))
    duration_days: Mapped[int] = mapped_column(Integer)
    tapering_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)

    schedule_class: Mapped[DrugScheduleClass] = mapped_column(
        SQLEnum(DrugScheduleClass), default=DrugScheduleClass.SCHEDULE_H
    )
    max_refills_allowed: Mapped[int] = mapped_column(Integer, default=0)
    dispensed_count: Mapped[int] = mapped_column(Integer, default=0)
    verbatim_transcript_quote: Mapped[str | None] = mapped_column(Text, nullable=True)

    prescription: Mapped["Prescription"] = relationship(back_populates="items")


class StaffAccount(Base):
    __tablename__ = "staff_accounts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(120))
    role: Mapped[StaffRole] = mapped_column(SQLEnum(StaffRole), index=True)
    clinic_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class PrescriptionPriceCheck(Base):
    __tablename__ = "prescription_price_checks"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    prescription_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("prescriptions.id"), nullable=True, index=True
    )
    source_type: Mapped[str] = mapped_column(String(24), default="SIGNED")  # SIGNED | UPLOADED
    valid_until: Mapped[datetime] = mapped_column(DateTime)
    is_within_6m: Mapped[bool] = mapped_column(Boolean, default=True)
    best_platform: Mapped[str | None] = mapped_column(String(80), nullable=True)
    best_total_inr: Mapped[float | None] = mapped_column(Float, nullable=True)
    highest_total_inr: Mapped[float | None] = mapped_column(Float, nullable=True)
    estimated_savings_inr: Mapped[float] = mapped_column(Float, default=0.0)
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    quotes: Mapped[list["PrescriptionPriceQuote"]] = relationship(
        back_populates="price_check", cascade="all, delete-orphan"
    )


class PrescriptionPriceQuote(Base):
    __tablename__ = "prescription_price_quotes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    price_check_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("prescription_price_checks.id"), index=True
    )
    canonical_salt_key: Mapped[str] = mapped_column(String(200), index=True)
    brand_name: Mapped[str] = mapped_column(String(140))
    dosage_strength: Mapped[str] = mapped_column(String(60))
    required_units: Mapped[int] = mapped_column(Integer, default=1)
    platform_name: Mapped[str] = mapped_column(String(80))
    platform_channel: Mapped[str] = mapped_column(String(24), default="ONLINE")  # ONLINE | GENERIC_STORE
    unit_price_inr: Mapped[float] = mapped_column(Float)
    delivery_fee_inr: Mapped[float] = mapped_column(Float, default=0.0)
    total_line_inr: Mapped[float] = mapped_column(Float)
    in_stock: Mapped[bool] = mapped_column(Boolean, default=True)
    is_best_for_item: Mapped[bool] = mapped_column(Boolean, default=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    price_check: Mapped["PrescriptionPriceCheck"] = relationship(back_populates="quotes")
