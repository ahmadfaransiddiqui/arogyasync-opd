from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

from pydantic import BaseModel, Field


class BasketQueryItem(BaseModel):
    salt_composition: str
    dosage_strength: str = ""
    quantity_units: int = Field(default=1, ge=1)
    frequency_en: str = "OD"
    prescribed_days: int | None = Field(default=None, ge=1)
    confirmed_days: int | None = Field(default=None, ge=1)


class BasketCompareRequest(BaseModel):
    items: list[BasketQueryItem] = Field(min_length=1)
    pincode: str | None = None
    confirmed_days: int | None = Field(default=None, ge=1)


@dataclass
class RxLineInput:
    salt_composition: str
    brand_name: str
    dosage_strength: str
    frequency_en: str
    duration_days: int
    schedule_class: str = "SCHEDULE_H"
    confirmed_days: int | None = None


@dataclass
class PlatformQuoteResult:
    canonical_salt_key: str
    brand_name: str
    dosage_strength: str
    required_units: int
    platform_name: str
    platform_channel: str
    unit_price_inr: float
    delivery_fee_inr: float
    total_line_inr: float
    in_stock: bool
    delivery_days: int = 1
    prescribed_days: int | None = None
    confirmed_days: int | None = None
    prescribed_units: int | None = None
    confirmed_units: int | None = None
    confirmed_line_inr: float | None = None
    is_best_for_item: bool = False


def normalize_salt_key(salt_composition: str, dosage_strength: str = "") -> str:
    raw = (salt_composition or "").strip().lower()
    parts = [p.strip() for p in re.split(r"[+,;/&]|\bplus\b|\band\b", raw) if p.strip()]
    cleaned_parts = [re.sub(r"\s+", " ", p) for p in parts] or ["unknown_salt"]
    cleaned_parts.sort()
    strength = re.sub(r"\s+", "", (dosage_strength or "").strip().lower())
    joined = " + ".join(cleaned_parts)
    return f"{joined} ({strength})" if strength else joined


def estimate_required_units(frequency_en: str, duration_days: int) -> int:
    days = max(1, int(duration_days or 1))
    freq_lower = (frequency_en or "").lower()
    if any(k in freq_lower for k in ("sos", "as needed", "when required")):
        doses_per_day = 1
    elif "qid" in freq_lower or "4 times" in freq_lower or "every 6 hour" in freq_lower:
        doses_per_day = 4
    elif "tid" in freq_lower or "3 times" in freq_lower or "thrice" in freq_lower or "every 8 hour" in freq_lower:
        doses_per_day = 3
    elif "bd" in freq_lower or "bid" in freq_lower or "twice" in freq_lower or "2 times" in freq_lower or "every 12 hour" in freq_lower:
        doses_per_day = 2
    else:
        doses_per_day = 1
    return max(1, days * doses_per_day)


def evaluate_six_month_validity(
    issued_at: datetime,
    now: datetime | None = None,
    window_days: int = 180,
) -> tuple[datetime, bool]:
    ref_now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    issued_naive = issued_at.replace(tzinfo=None) if issued_at.tzinfo else issued_at
    valid_until = issued_naive + timedelta(days=window_days)
    is_within_6m = ref_now <= valid_until
    return valid_until, is_within_6m


def _mock_unit_price(platform_name: str, canonical_key: str, multiplier: float) -> float:
    digest = hashlib.sha256(f"{platform_name}:{canonical_key}".encode("utf-8")).hexdigest()
    base_unit_inr = round(2.5 + (int(digest[:4], 16) % 140) * 0.15, 2)
    return round(base_unit_inr * multiplier, 2)


def _v3_platforms() -> list[tuple[str, str, float, float, int]]:
    # (platform_name, channel, multiplier, delivery_fee_inr, expected_delivery_days)
    return [
        ("JanAushadhi Kendra", "GENERIC_STORE", 0.45, 0.0, 1),
        ("Local Pharmacy (Day-0)", "LOCAL_PHARMACY", 0.88, 0.0, 0),
        ("Tata 1mg", "ONLINE", 0.92, 25.0, 2),
        ("PharmEasy", "ONLINE", 0.96, 30.0, 2),
        ("Apollo Pharmacy", "ONLINE", 1.05, 35.0, 1),
    ]


def compare_basket_prices(payload: BasketCompareRequest) -> dict:
    platforms = _v3_platforms()
    platform_baskets: list[dict] = []
    item_breakdowns: list[dict] = []

    for item in payload.items:
        salt_key = normalize_salt_key(item.salt_composition, item.dosage_strength)
        prescribed_days = item.prescribed_days
        effective_confirmed_days = item.confirmed_days or payload.confirmed_days
        qty = (
            estimate_required_units(item.frequency_en, prescribed_days)
            if prescribed_days
            else max(1, int(item.quantity_units))
        )
        confirmed_qty = (
            estimate_required_units(item.frequency_en, effective_confirmed_days)
            if effective_confirmed_days
            else None
        )

        quotes = []
        for p_name, channel, mult, deliv, deliv_days in platforms:
            unit_p = _mock_unit_price(p_name, salt_key, mult)
            line_total = round(unit_p * qty + deliv, 2)
            confirmed_total = (
                round(unit_p * confirmed_qty + deliv, 2)
                if confirmed_qty is not None
                else None
            )
            quotes.append({
                "platform": p_name,
                "channel": channel,
                "unit_price_inr": unit_p,
                "quantity_units": qty,
                "confirmed_quantity_units": confirmed_qty,
                "delivery_days": deliv_days,
                "line_total_inr": line_total,
                "confirmed_line_total_inr": confirmed_total,
                "delivery_fee_inr": deliv,
            })
        cheapest = min(quotes, key=lambda q: q["line_total_inr"])
        fastest_local = next((q for q in quotes if q["delivery_days"] == 0), quotes[0])
        item_breakdowns.append({
            "salt_composition": item.salt_composition,
            "dosage_strength": item.dosage_strength,
            "canonical_salt_key": salt_key,
            "quantity_units": qty,
            "prescribed_days": prescribed_days,
            "confirmed_days": effective_confirmed_days,
            "confirmed_quantity_units": confirmed_qty,
            "cheapest_platform": cheapest["platform"],
            "fastest_local_platform": fastest_local["platform"],
            "quotes": quotes,
        })

    for p_name, channel, mult, deliv, deliv_days in platforms:
        meds_subtotal = round(
            sum(
                _mock_unit_price(
                    p_name,
                    normalize_salt_key(it.salt_composition, it.dosage_strength),
                    mult,
                )
                * (
                    estimate_required_units(it.frequency_en, it.prescribed_days)
                    if it.prescribed_days
                    else max(1, int(it.quantity_units))
                )
                for it in payload.items
            ),
            2,
        )
        total_inr = round(meds_subtotal + deliv, 2)
        platform_baskets.append({
            "platform": p_name,
            "channel": channel,
            "delivery_days": deliv_days,
            "medicines_subtotal_inr": meds_subtotal,
            "delivery_fee_inr": deliv,
            "total_inr": total_inr,
        })

    platform_baskets.sort(key=lambda b: b["total_inr"])
    best = platform_baskets[0] if platform_baskets else None
    worst = platform_baskets[-1] if platform_baskets else None
    savings = round((worst["total_inr"] - best["total_inr"]) if (best and worst) else 0.0, 2)

    return {
        "best_platform": best["platform"] if best else None,
        "best_total_inr": best["total_inr"] if best else None,
        "estimated_savings_inr": savings,
        "platforms": platform_baskets,
        "items": item_breakdowns,
    }


async def _fetch_platform_quotes_for_item(
    platform_name: str,
    platform_channel: str,
    price_multiplier: float,
    delivery_fee: float,
    delivery_days: int,
    canonical_key: str,
    brand_name: str,
    strength: str,
    required_units: int,
    prescribed_days: int,
    confirmed_days: int | None,
    confirmed_units: int | None,
) -> PlatformQuoteResult:
    await asyncio.sleep(0.02)
    digest = hashlib.sha256(f"{platform_name}:{canonical_key}".encode("utf-8")).hexdigest()
    unit_price = _mock_unit_price(platform_name, canonical_key, price_multiplier)
    total_line = round(unit_price * required_units + delivery_fee, 2)
    confirmed_line = (
        round(unit_price * confirmed_units + delivery_fee, 2)
        if confirmed_units is not None
        else None
    )
    in_stock = (int(digest[4:6], 16) % 10) != 0
    return PlatformQuoteResult(
        canonical_salt_key=canonical_key,
        brand_name=brand_name,
        dosage_strength=strength,
        required_units=required_units,
        platform_name=platform_name,
        platform_channel=platform_channel,
        unit_price_inr=unit_price,
        delivery_fee_inr=delivery_fee,
        total_line_inr=total_line,
        in_stock=in_stock,
        delivery_days=delivery_days,
        prescribed_days=prescribed_days,
        confirmed_days=confirmed_days,
        prescribed_units=required_units,
        confirmed_units=confirmed_units,
        confirmed_line_inr=confirmed_line,
        is_best_for_item=False,
    )


async def compare_prescription_prices(
    items: Iterable[RxLineInput],
    issued_at: datetime,
    now: datetime | None = None,
    confirmed_days_override: int | None = None,
) -> dict:
    valid_until, is_within_6m = evaluate_six_month_validity(issued_at=issued_at, now=now)

    platforms = [
        ("JanAushadhi Kendra", "GENERIC_STORE", 0.45, 0.0, 1),
        ("Local Pharmacy (Day-0)", "LOCAL_PHARMACY", 0.88, 0.0, 0),
        ("Tata 1mg (Dev Mock)", "ONLINE", 0.92, 25.0, 2),
        ("PharmEasy (Dev Mock)", "ONLINE", 0.96, 30.0, 2),
        ("Apollo Pharmacy (Dev Mock)", "ONLINE", 1.05, 35.0, 1),
    ]

    item_list = list(items)
    all_quotes: list[PlatformQuoteResult] = []

    for item in item_list:
        salt_key = normalize_salt_key(item.salt_composition, item.dosage_strength)
        prescribed_days = max(1, int(item.duration_days or 1))
        req_units = estimate_required_units(item.frequency_en, prescribed_days)
        effective_confirmed_days = item.confirmed_days or confirmed_days_override
        confirmed_units = (
            estimate_required_units(item.frequency_en, effective_confirmed_days)
            if effective_confirmed_days
            else None
        )

        tasks = [
            _fetch_platform_quotes_for_item(
                platform_name=p_name,
                platform_channel=p_channel,
                price_multiplier=mult,
                delivery_fee=deliv,
                delivery_days=deliv_days,
                canonical_key=salt_key,
                brand_name=item.brand_name,
                strength=item.dosage_strength,
                required_units=req_units,
                prescribed_days=prescribed_days,
                confirmed_days=effective_confirmed_days,
                confirmed_units=confirmed_units,
            )
            for p_name, p_channel, mult, deliv, deliv_days in platforms
        ]
        item_quotes: list[PlatformQuoteResult] = await asyncio.gather(*tasks)
        in_stock_quotes = [q for q in item_quotes if q.in_stock] or item_quotes
        best_quote = min(in_stock_quotes, key=lambda q: q.total_line_inr)
        best_quote.is_best_for_item = True
        all_quotes.extend(item_quotes)

    platform_totals: dict[str, float] = {}
    for p_name, _, _, _, _ in platforms:
        p_quotes = [q for q in all_quotes if q.platform_name == p_name]
        if p_quotes:
            platform_totals[p_name] = round(sum(q.total_line_inr for q in p_quotes), 2)

    if platform_totals:
        best_platform = min(platform_totals, key=lambda k: platform_totals[k])
        best_total = platform_totals[best_platform]
        highest_total = max(platform_totals.values())
        estimated_savings = round(max(0.0, highest_total - best_total), 2)
    else:
        best_platform = None
        best_total = None
        highest_total = None
        estimated_savings = 0.0

    return {
        "valid_until": valid_until,
        "is_within_6m": is_within_6m,
        "best_platform": best_platform,
        "best_total_inr": best_total,
        "highest_total_inr": highest_total,
        "estimated_savings_inr": estimated_savings,
        "platform_totals_inr": platform_totals,
        "quotes": all_quotes,
    }
