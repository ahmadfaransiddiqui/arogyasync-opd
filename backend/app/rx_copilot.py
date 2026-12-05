import uuid
from datetime import datetime, timezone
from pydantic import BaseModel, Field
from app.models import DrugScheduleClass


class TaperStep(BaseModel):
    step_order: int = Field(ge=1)
    days_label: str
    dose_instruction_en: str
    dose_instruction_hi: str


class ExtractedRxItem(BaseModel):
    salt_composition: str
    brand_name: str
    dosage_strength: str
    frequency_en: str
    frequency_hi: str
    duration_days: int = Field(ge=1)
    tapering_steps: list[TaperStep] = Field(default_factory=list)
    schedule_class: DrugScheduleClass = DrugScheduleClass.SCHEDULE_H
    max_refills_allowed: int = Field(default=0, ge=0)
    verbatim_transcript_quote: str | None = None
    needs_clinician_check: bool = False
    check_reason: str | None = None


class HinglishRxExtraction(BaseModel):
    diagnosis_icd10: str | None = None
    diagnosis_text: str
    soap_assessment_summary: str
    items: list[ExtractedRxItem] = Field(default_factory=list)


def format_tapering_text(steps: list[TaperStep]) -> str | None:
    if not steps:
        return None
    en_parts = [f"Step {s.step_order} ({s.days_label}): {s.dose_instruction_en}" for s in steps]
    hi_parts = [f"चरण {s.step_order} ({s.days_label}): {s.dose_instruction_hi}" for s in steps]
    return " | ".join(en_parts) + " // " + " | ".join(hi_parts)


def build_bilingual_rx_payload(
    prescription_id: uuid.UUID,
    patient_name: str,
    uhid: str,
    diagnosis_text: str,
    diagnosis_icd10: str | None,
    items: list[dict],
) -> dict:
    signed_ts = datetime.now(timezone.utc).isoformat()
    formatted_lines = []
    for idx, item in enumerate(items, start=1):
        formatted_lines.append({
            "line": idx,
            "medicine": f"{item['brand_name']} ({item['salt_composition']} {item['dosage_strength']})",
            "en_schedule": f"{item['frequency_en']} for {item['duration_days']} days",
            "hi_schedule": f"{item['frequency_hi']} ({item['duration_days']} दिन)",
            "tapering": item.get("tapering_instructions"),
            "schedule_class": item["schedule_class"],
        })

    fhir_bundle = {
        "resourceType": "Bundle",
        "id": str(prescription_id),
        "type": "document",
        "timestamp": signed_ts,
        "entry": [
            {
                "resource": {
                    "resourceType": "Patient",
                    "identifier": [{"system": "urn:arogyasync:uhid", "value": uhid}],
                    "name": [{"text": patient_name}],
                }
            },
            {
                "resource": {
                    "resourceType": "Condition",
                    "code": {
                        "coding": [
                            {
                                "system": "http://hl7.org/fhir/sid/icd-10",
                                "code": diagnosis_icd10 or "UNSPECIFIED",
                                "display": diagnosis_text,
                            }
                        ],
                        "text": diagnosis_text,
                    },
                }
            },
        ],
    }

    return {
        "prescription_id": str(prescription_id),
        "signed_at_utc": signed_ts,
        "patient_uhid": uhid,
        "bilingual_items": formatted_lines,
        "fhir_r4_bundle": fhir_bundle,
    }
