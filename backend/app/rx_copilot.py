import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from pydantic import BaseModel, Field

# Optional LLM imports - gracefully handled if not available
try:
    import httpx
    HTTPX_AVAILABLE = True
except ImportError:
    HTTPX_AVAILABLE = False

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


# =====================================================================
# Phase 5: AI Intelligence — Structured & Bilingual Rx Parser
# =====================================================================

class ParsedPrescriptionItem(BaseModel):
    """Single medicine item extracted from prescription text."""
    salt_composition: str
    brand_name: str
    dosage_strength: str
    frequency_en: str
    frequency_hi: str
    duration_days: int
    instructions_en: str = ""
    instructions_hi: str = ""
    confidence: float = Field(ge=0.0, le=1.0, default=0.8)
    needs_clinician_check: bool = False
    check_reason: str | None = None


class ParsePrescriptionResponse(BaseModel):
    """Response from prescription text parsing."""
    diagnosis_text: str = ""
    diagnosis_icd10: str | None = None
    items: list[ParsedPrescriptionItem] = Field(default_factory=list)
    raw_text: str
    language: str
    parser_used: str  # "llm" | "regex_fallback"
    overall_confidence: float = Field(ge=0.0, le=1.0, default=0.0)


# Clinical dictionary for regex fallback
CLINICAL_DICTIONARY = {
    # Common salts and their variations
    "paracetamol": ["paracetamol", "acetaminophen", "pcm", "crocin", "dolo", "calpol"],
    "ibuprofen": ["ibuprofen", "brufen", "ibu", "advil"],
    "amoxicillin": ["amoxicillin", "amoxil", "mox", "augmentin"],
    "azithromycin": ["azithromycin", "azithral", "azee", "zithromax"],
    "cefixime": ["cefixime", "taxem", "cefspan", "suprax"],
    "metformin": ["metformin", "glyciphage", "glucophage"],
    "atorvastatin": ["atorvastatin", "atorva", "lipitor", "statin"],
    "pantoprazole": ["pantoprazole", "pantocid", "protonix"],
    "omeprazole": ["omeprazole", "ocid", "losec", "prilosec"],
    "amitriptyline": ["amitriptyline", "tryptomer"],
    "diazepam": ["diazepam", "valium", "calmpose"],
    "lorazepam": ["lorazepam", "ativan", "larpose"],
    "levocetirizine": ["levocetirizine", "levoce", "xyzal"],
    "cetirizine": ["cetirizine", "zyrtec", "cetzine"],
    "montelukast": ["montelukast", "montair", "singulair"],
    "rabeprazole": ["rabeprazole", "rablet", "aciphex"],
    "esomeprazole": ["esomeprazole", "nexium", "esoz"],
    "losartan": ["losartan", "losar", "cozaar"],
    "telmisartan": ["telmisartan", "telsar", "micardis"],
    "amlodipine": ["amlodipine", "amlong", "norvasc"],
    "hydrochlorothiazide": ["hydrochlorothiazide", "hctz", "hydrodiuril"],
    "metoprolol": ["metoprolol", "metolar", "lopressor"],
    "bisoprolol": ["bisoprolol", "bisolol", "zebeta"],
    "clopidogrel": ["clopidogrel", "clopitab", "plavix"],
    "aspirin": ["aspirin", "acetylsalicylic acid", "ecosprin", "disprin"],
    "rosuvastatin": ["rosuvastatin", "rosuvas", "crestor"],
    "glimepiride": ["glimepiride", "amaryl", "glimy"],
    "gliclazide": ["gliclazide", "diamicron", "reclide"],
    "sitagliptin": ["sitagliptin", "sitagliptin phosphate", "januvia"],
    "linagliptin": ["linagliptin", "trajenta"],
    "empagliflozin": ["empagliflozin", "jardiance"],
    "dapagliflozin": ["dapagliflozin", "forxiga"],
    "insulin glargine": ["insulin glargine", "lantus", "basalog"],
    "insulin aspart": ["insulin aspart", "novorapid", "fiasp"],
    "insulin human": ["insulin human", "huminsulin", "actrapid"],
    "prednisolone": ["prednisolone", "wysolone", "omnacortil"],
    "defazacort": ["defazacort", "defcort"],
    "albendazole": ["albendazole", "zentel", "noworm"],
    "mebendazole": ["mebendazole", "mebex", "vermox"],
    "fluconazole": ["fluconazole", "fluka", "diflucan"],
    "metronidazole": ["metronidazole", "flagyl", "metrogyl"],
    "ornidazole": ["ornidazole", "ornida"],
    "domperidone": ["domperidone", "domstal", "motilium"],
    "ondansetron": ["ondansetron", "emset", "zofran"],
    "pantoprazole + domperidone": ["pantoprazole + domperidone", "pantocid d", "pantop d"],
    "rabeprazole + domperidone": ["rabeprazole + domperidone", "rablet d", "rabeprazole domperidone"],
    "cefixime + ofloxacin": ["cefixime + ofloxacin", "taxem o", "cefspan o"],
    "amoxicillin + clavulanic acid": ["amoxicillin + clavulanic acid", "augmentin", "mox clav"],
    "paracetamol + ibuprofen": ["paracetamol + ibuprofen", "combiflam", "flexon"],
    "paracetamol + caffeine": ["paracetamol + caffeine", "saridon"],
    "diclofenac": ["diclofenac", "vovran", "voltaren"],
    "aceclofenac": ["aceclofenac", "hifenac", "zerodol"],
    "etoricoxib": ["etoricoxib", "nucoxia", "arcoxia"],
    "naproxen": ["naproxen", "naprosyn"],
    "thiocolchicoside": ["thiocolchicoside", "myoril", "coltram"],
    "tolperisone": ["tolperisone", "tolperitas", "mydocalm"],
    "baclofen": ["baclofen", "lioresal"],
    "tizanidine": ["tizanidine", "zanaflex", "tizan"],
}

# Frequency patterns
FREQUENCY_PATTERNS = [
    (r"\b(?:od|once\s+daily|once\s+a\s+day|1\s*[xX]\s*daily|ek\s+baar)\b", "Once daily", "दिन में एक बार", 1),
    (r"\b(?:bd|bid|twice\s+daily|twice\s+a\s+day|2\s*[xX]\s*daily|do\s+baar)\b", "Twice daily", "दिन में दो बार", 2),
    (r"\b(?:tid|three\s+times\s+daily|thrice\s+daily|3\s*[xX]\s*daily|teen\s+baar)\b", "Three times daily", "दिन में तीन बार", 3),
    (r"\b(?:qid|four\s+times\s+daily|4\s*[xX]\s*daily|chaar\s+baar)\b", "Four times daily", "दिन में चार बार", 4),
    (r"\b(?:sos|as\s+needed|when\s+required|prn|zaroorat\s+pade)\b", "SOS", "जरूरत पड़ने पर", 1),
    (r"\b(?:hs|at\s+bedtime|night|raat\s+ko)\b", "At bedtime", "रात को सोते समय", 1),
    (r"\b(?:ac|before\s+meal|meal\s+before|khana\s+se\s+pehle)\b", "Before meals", "खाने से पहले", 1),
    (r"\b(?:pc|after\s+meal|meal\s+after|khana\s+ke\s+baad)\b", "After meals", "खाने के बाद", 1),
]

# Duration patterns
DURATION_PATTERNS = [
    (r"(\d+)\s*(?:days?|din|दिन)", 1),
    (r"(\d+)\s*(?:weeks?|hafta|हफ्ते?)", 7),
    (r"(\d+)\s*(?:months?|mahine?|महीने?)", 30),
]

# Dosage strength patterns
STRENGTH_PATTERNS = [
    r"(\d+(?:\.\d+)?)\s*(?:mg|mcg|µg|g|ml|units?|iu)\b",
    r"(\d+(?:\.\d+)?)\s*(?:milligram|microgram|gram|milliliter)",
]


def _normalize_salt(text: str) -> str:
    """Normalize salt name using clinical dictionary."""
    text_lower = text.lower().strip()
    for canonical, variants in CLINICAL_DICTIONARY.items():
        for variant in variants:
            if variant in text_lower:
                return canonical.title()
    return text.title()


def _extract_frequency(text: str) -> tuple[str, str, int]:
    """Extract frequency from text, return (en, hi, doses_per_day)."""
    text_lower = text.lower()
    for pattern, en, hi, doses in FREQUENCY_PATTERNS:
        if re.search(pattern, text_lower):
            return en, hi, doses
    return "Once daily", "दिन में एक बार", 1


def _extract_duration(text: str) -> int:
    """Extract duration in days from text."""
    text_lower = text.lower()
    for pattern, multiplier in DURATION_PATTERNS:
        match = re.search(pattern, text_lower)
        if match:
            return int(match.group(1)) * multiplier
    return 5  # Default


def _extract_strength(text: str) -> str:
    """Extract dosage strength from text."""
    for pattern in STRENGTH_PATTERNS:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(0).strip()
    return ""


def _detect_language(text: str) -> str:
    """Simple language detection for Hindi/English."""
    hindi_chars = len(re.findall(r"[ऀ-ॿ]", text))
    total_chars = len(re.findall(r"[\w]", text))
    if total_chars > 0 and hindi_chars / total_chars > 0.3:
        return "hi"
    return "en"


def _parse_with_regex_fallback(raw_text: str, language: str) -> ParsePrescriptionResponse:
    """Deterministic regex-based parsing fallback."""
    lines = [line.strip() for line in raw_text.split("\n") if line.strip()]
    items = []
    diagnosis_text = ""
    diagnosis_icd10 = None

    # Simple diagnosis extraction (first line that looks like a diagnosis)
    for line in lines:
        if any(kw in line.lower() for kw in ["diagnosis", "dx:", "assessment", "impression"]):
            diagnosis_text = line.split(":", 1)[-1].strip() if ":" in line else line
            break

    # Parse medicine lines
    for line in lines:
        # Skip obvious non-medicine lines
        if any(kw in line.lower() for kw in ["diagnosis", "dx:", "assessment", "impression", "advice", "follow", "review", "next", "appointment"]):
            continue

        # Try to find medicine pattern: Name Strength Frequency Duration
        salt = ""
        brand = ""
        strength = ""
        freq_en = "Once daily"
        freq_hi = "दिन में एक बार"
        duration = 5
        instructions_en = ""
        instructions_hi = ""
        confidence = 0.6

        # Extract strength
        strength = _extract_strength(line)

        # Extract frequency
        freq_en, freq_hi, _ = _extract_frequency(line)

        # Extract duration
        duration = _extract_duration(line)

        # Extract salt/brand - simple heuristic: first word(s) before strength
        clean_line = re.sub(STRENGTH_PATTERNS[0], "", line, flags=re.IGNORECASE)
        clean_line = re.sub(r"\b(?:tab|tablet|cap|capsule|syrup|injection|inj|od|bd|tid|qid|sos|hs|ac|pc|daily|daily|times|day|week|month)\b", "", clean_line, flags=re.IGNORECASE)
        clean_line = re.sub(r"\d+", "", clean_line)
        clean_line = re.sub(r"[.,;:]+", " ", clean_line)
        tokens = [t for t in clean_line.split() if len(t) > 2]

        if tokens:
            # First token(s) likely salt/brand
            potential_salt = " ".join(tokens[:2])
            salt = _normalize_salt(potential_salt)
            brand = tokens[0].title()

        if salt:
            items.append(ParsedPrescriptionItem(
                salt_composition=salt,
                brand_name=brand or salt,
                dosage_strength=strength or "Standard",
                frequency_en=freq_en,
                frequency_hi=freq_hi,
                duration_days=duration,
                instructions_en=instructions_en or f"Take {freq_en.lower()} for {duration} days",
                instructions_hi=instructions_hi or f"{freq_hi} {duration} दिन तक लें",
                confidence=confidence,
                needs_clinician_check=confidence < 0.7,
                check_reason="Low confidence extraction - please verify" if confidence < 0.7 else None,
            ))

    overall_confidence = sum(i.confidence for i in items) / len(items) if items else 0.0

    return ParsePrescriptionResponse(
        diagnosis_text=diagnosis_text or "Not specified",
        diagnosis_icd10=diagnosis_icd10,
        items=items,
        raw_text=raw_text,
        language=language,
        parser_used="regex_fallback",
        overall_confidence=overall_confidence,
    )


def _build_llm_prompt(raw_text: str, language: str) -> str:
    """Build prompt for LLM-based extraction."""
    return f"""You are a medical prescription parser for an Indian OPD system. Extract structured medicine information from the following prescription text.

Prescription text:
{raw_text}

Language: {language}

Return ONLY valid JSON with this exact structure:
{{
  "diagnosis_text": "string",
  "diagnosis_icd10": "string or null",
  "items": [
    {{
      "salt_composition": "string",
      "brand_name": "string",
      "dosage_strength": "string",
      "frequency_en": "string",
      "frequency_hi": "string",
      "duration_days": integer,
      "instructions_en": "string",
      "instructions_hi": "string",
      "confidence": float (0.0-1.0),
      "needs_clinician_check": boolean,
      "check_reason": "string or null"
    }}
  ]
}}

Rules:
- Use standard Indian brand names and salt compositions
- Frequency must be in both English and Hindi (e.g., "Twice daily" / "दिन में दो बार")
- Duration in days (integer)
- Confidence reflects extraction certainty
- Flag items needing clinician review (ambiguous dosing, high-risk drugs)
- ICD-10 code if diagnosis is clear, else null"""


async def _call_openai_api(prompt: str, api_key: str) -> dict:
    """Call OpenAI API for prescription parsing."""
    if not HTTPX_AVAILABLE:
        raise RuntimeError("httpx not available")

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": "gpt-4o-mini",
                "messages": [
                    {"role": "system", "content": "You are a medical prescription parser. Return only valid JSON."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.1,
                "max_tokens": 2000,
                "response_format": {"type": "json_object"},
            },
        )
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        return json.loads(content)


async def _call_gemini_api(prompt: str, api_key: str) -> dict:
    """Call Google Gemini API for prescription parsing."""
    if not HTTPX_AVAILABLE:
        raise RuntimeError("httpx not available")

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={api_key}",
            headers={"Content-Type": "application/json"},
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.1,
                    "maxOutputTokens": 2000,
                    "responseMimeType": "application/json",
                },
            },
        )
        response.raise_for_status()
        data = response.json()
        content = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(content)


async def _call_nvidia_api(prompt: str, api_key: str) -> dict:
    """Call NVIDIA NIM API for prescription parsing."""
    if not HTTPX_AVAILABLE:
        raise RuntimeError("httpx not available")

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            "https://integrate.api.nvidia.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": "meta/llama-3.1-70b-instruct",
                "messages": [
                    {"role": "system", "content": "You are a medical prescription parser. Return only valid JSON."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.1,
                "max_tokens": 2000,
            },
        )
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        return json.loads(content)


async def parse_prescription_text(raw_text: str, language: str = "en") -> ParsePrescriptionResponse:
    """
    Parse prescription text into structured medicine items.

    Uses LLM (OpenAI/Gemini/NVIDIA) when API keys are configured,
    falls back to deterministic regex/clinical dictionary when offline.

    Args:
        raw_text: Raw prescription text (doctor's dictation or typed notes)
        language: "en" or "hi" for output language preference

    Returns:
        ParsePrescriptionResponse with structured items and confidence scores
    """
    # Detect language if not specified
    if language == "auto":
        language = _detect_language(raw_text)

    # Check for available LLM API keys
    openai_key = os.getenv("OPENAI_API_KEY")
    gemini_key = os.getenv("GEMINI_API_KEY")
    nvidia_key = os.getenv("NVIDIA_API_KEY")

    # Try LLM parsing if any key is available
    if openai_key or gemini_key or nvidia_key:
        prompt = _build_llm_prompt(raw_text, language)

        # Try each available API in order of preference
        for api_name, api_key, api_func in [
            ("openai", openai_key, _call_openai_api),
            ("gemini", gemini_key, _call_gemini_api),
            ("nvidia", nvidia_key, _call_nvidia_api),
        ]:
            if api_key:
                try:
                    result = await api_func(prompt, api_key)
                    items = [
                        ParsedPrescriptionItem(**item)
                        for item in result.get("items", [])
                    ]
                    overall_confidence = (
                        sum(i.confidence for i in items) / len(items) if items else 0.0
                    )
                    return ParsePrescriptionResponse(
                        diagnosis_text=result.get("diagnosis_text", ""),
                        diagnosis_icd10=result.get("diagnosis_icd10"),
                        items=items,
                        raw_text=raw_text,
                        language=language,
                        parser_used=f"llm_{api_name}",
                        overall_confidence=overall_confidence,
                    )
                except Exception as e:
                    # Log and continue to next API
                    import logging
                    logging.getLogger(__name__).warning(f"{api_name} API failed: {e}, trying next...")
                    continue

    # Fallback to regex-based parsing
    return _parse_with_regex_fallback(raw_text, language)
