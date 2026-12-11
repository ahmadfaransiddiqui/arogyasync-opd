from __future__ import annotations

import asyncio
import hashlib
import math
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


# =====================================================================
# Smart Split-Order Medicine Optimizer
# =====================================================================

@dataclass
class PackInfo:
    """Information about a medicine pack size."""
    pack_size: int  # Number of units per pack (e.g., 10 tablets, 14 capsules)
    unit_price_inr: float  # Price per unit
    platform_name: str
    platform_channel: str
    delivery_days: int
    delivery_fee_inr: float


@dataclass
class SplitOrderItemResult:
    """Result for a single item in the split-order optimization."""
    salt_composition: str
    dosage_strength: str
    canonical_salt_key: str
    total_required_units: int
    local_bridge_units: int  # Units to buy locally (bridge until online arrives)
    online_units: int  # Units to buy online
    local_packs: int  # Whole packs to buy locally
    online_packs: int  # Whole packs to buy online
    local_total_inr: float
    online_total_inr: float
    combined_total_inr: float
    best_local_platform: str
    best_online_platform: str
    savings_vs_local_only: float
    savings_vs_online_only: float


@dataclass
class SmartSplitOrderResult:
    """Overall result of the smart split-order optimization."""
    items: list[SplitOrderItemResult]
    total_local_only_inr: float
    total_online_only_inr: float
    total_split_order_inr: float
    total_savings_vs_local_only: float
    total_savings_vs_online_only: float
    recommended_strategy: str  # "LOCAL_ONLY", "ONLINE_ONLY", "SPLIT_ORDER"


def _get_pack_size_for_item(salt_key: str, platform_name: str) -> int:
    """
    Determine pack size for a given item and platform.
    Uses deterministic hash-based pack sizes for consistency.
    Common pack sizes: 10, 14, 15, 20, 30, 60
    """
    digest = hashlib.sha256(f"{platform_name}:{salt_key}:pack".encode("utf-8")).hexdigest()
    pack_options = [10, 14, 15, 20, 30, 60]
    return pack_options[int(digest[:2], 16) % len(pack_options)]


def _round_up_to_packs(units: int, pack_size: int) -> int:
    """Round up units to whole packs."""
    return math.ceil(units / pack_size) * pack_size


def calculate_smart_split_order(
    items: Iterable[RxLineInput],
    issued_at: datetime,
    local_bridge_days: int = 2,
    now: datetime | None = None,
    confirmed_days_override: int | None = None,
) -> SmartSplitOrderResult:
    """
    Calculate optimal split-order strategy for prescriptions.

    Args:
        items: Prescription items to optimize
        issued_at: Prescription issue date
        local_bridge_days: Days of local supply needed until online delivery arrives
        now: Current time (for 6-month validity check)
        confirmed_days_override: Override confirmed days for reorder scenarios

    Returns:
        SmartSplitOrderResult with per-item and total optimization
    """
    valid_until, is_within_6m = evaluate_six_month_validity(issued_at=issued_at, now=now)
    if not is_within_6m:
        raise ValueError("Prescription is older than 6 months (180 days)")

    platforms = [
        ("JanAushadhi Kendra", "GENERIC_STORE", 0.45, 0.0, 1),
        ("Local Pharmacy (Day-0)", "LOCAL_PHARMACY", 0.88, 0.0, 0),
        ("Tata 1mg (Dev Mock)", "ONLINE", 0.92, 25.0, 2),
        ("PharmEasy (Dev Mock)", "ONLINE", 0.96, 30.0, 2),
        ("Apollo Pharmacy (Dev Mock)", "ONLINE", 1.05, 35.0, 1),
    ]

    item_list = list(items)
    item_results: list[SplitOrderItemResult] = []

    total_local_only = 0.0
    total_online_only = 0.0
    total_split_order = 0.0

    for item in item_list:
        salt_key = normalize_salt_key(item.salt_composition, item.dosage_strength)
        prescribed_days = max(1, int(item.duration_days or 1))
        effective_confirmed_days = item.confirmed_days or confirmed_days_override

        # Calculate total units needed based on confirmed days (or prescribed days)
        total_days = effective_confirmed_days if effective_confirmed_days else prescribed_days
        total_required_units = estimate_required_units(item.frequency_en, total_days)

        # Find best local-only platform (delivery_days <= 1: same-day or next-day)
        local_only_platforms = [p for p in platforms if p[4] <= 1]
        best_local_only = None
        best_local_only_price = float('inf')

        for p_name, p_channel, mult, deliv, deliv_days in local_only_platforms:
            unit_p = _mock_unit_price(p_name, salt_key, mult)
            pack_size = _get_pack_size_for_item(salt_key, p_name)
            packs_needed = _round_up_to_packs(total_required_units, pack_size)
            total_cost = round(unit_p * packs_needed + deliv, 2)
            if total_cost < best_local_only_price:
                best_local_only_price = total_cost
                best_local_only = (p_name, p_channel, mult, deliv, deliv_days, unit_p, pack_size)

        # Find best online-only platform (delivery_days >= 1)
        online_only_platforms = [p for p in platforms if p[4] >= 1]
        best_online_only = None
        best_online_only_price = float('inf')

        for p_name, p_channel, mult, deliv, deliv_days in online_only_platforms:
            unit_p = _mock_unit_price(p_name, salt_key, mult)
            pack_size = _get_pack_size_for_item(salt_key, p_name)
            packs_needed = _round_up_to_packs(total_required_units, pack_size)
            total_cost = round(unit_p * packs_needed + deliv, 2)
            if total_cost < best_online_only_price:
                best_online_only_price = total_cost
                best_online_only = (p_name, p_channel, mult, deliv, deliv_days, unit_p, pack_size)

        # Local-only total
        total_local_only += best_local_only_price

        # Online-only total
        total_online_only += best_online_only_price

        # For split-order: find best bridge platform (delivery_days == 0: immediate pickup)
        bridge_platforms = [p for p in platforms if p[4] == 0]
        best_bridge = None
        best_bridge_price = float('inf')

        for p_name, p_channel, mult, deliv, deliv_days in bridge_platforms:
            unit_p = _mock_unit_price(p_name, salt_key, mult)
            pack_size = _get_pack_size_for_item(salt_key, p_name)
            packs_needed = _round_up_to_packs(total_required_units, pack_size)
            total_cost = round(unit_p * packs_needed + deliv, 2)
            if total_cost < best_bridge_price:
                best_bridge_price = total_cost
                best_bridge = (p_name, p_channel, mult, deliv, deliv_days, unit_p, pack_size)

        # Calculate split order: local bridge + online remainder
        if best_bridge and best_online_only:
            local_platform_name, _, _, _, local_deliv_days, local_unit_price, local_pack_size = best_bridge
            online_platform_name, _, _, online_deliv_fee, online_deliv_days, online_unit_price, online_pack_size = best_online_only

            # Bridge units needed for local_bridge_days
            bridge_units = estimate_required_units(item.frequency_en, local_bridge_days)
            bridge_packs = _round_up_to_packs(bridge_units, local_pack_size)
            local_total = round(local_unit_price * bridge_packs, 2)

            # Online units for remaining days
            remaining_days = max(0, total_days - local_bridge_days)
            online_units = estimate_required_units(item.frequency_en, remaining_days)
            online_packs = _round_up_to_packs(online_units, online_pack_size)
            online_total = round(online_unit_price * online_packs + online_deliv_fee, 2)

            combined_total = round(local_total + online_total, 2)
            total_split_order += combined_total

            savings_vs_local = round(best_local_only_price - combined_total, 2)
            savings_vs_online = round(best_online_only_price - combined_total, 2)

            item_results.append(SplitOrderItemResult(
                salt_composition=item.salt_composition,
                dosage_strength=item.dosage_strength,
                canonical_salt_key=salt_key,
                total_required_units=total_required_units,
                local_bridge_units=bridge_packs,
                online_units=online_packs,
                local_packs=bridge_packs // local_pack_size,
                online_packs=online_packs // online_pack_size,
                local_total_inr=local_total,
                online_total_inr=online_total,
                combined_total_inr=combined_total,
                best_local_platform=local_platform_name,
                best_online_platform=online_platform_name,
                savings_vs_local_only=savings_vs_local,
                savings_vs_online_only=savings_vs_online,
            ))
        else:
            # Fallback if no suitable platforms
            total_split_order += best_local_price
            item_results.append(SplitOrderItemResult(
                salt_composition=item.salt_composition,
                dosage_strength=item.dosage_strength,
                canonical_salt_key=salt_key,
                total_required_units=total_required_units,
                local_bridge_units=total_required_units,
                online_units=0,
                local_packs=1,
                online_packs=0,
                local_total_inr=best_local_price,
                online_total_inr=0.0,
                combined_total_inr=best_local_price,
                best_local_platform=best_local[0] if best_local else "Unknown",
                best_online_platform="N/A",
                savings_vs_local_only=0.0,
                savings_vs_online_only=0.0,
            ))

    total_savings_vs_local = round(total_local_only - total_split_order, 2)
    total_savings_vs_online = round(total_online_only - total_split_order, 2)

    # Determine recommended strategy
    if total_split_order <= total_local_only and total_split_order <= total_online_only:
        recommended = "SPLIT_ORDER"
    elif total_local_only <= total_online_only:
        recommended = "LOCAL_ONLY"
    else:
        recommended = "ONLINE_ONLY"

    return SmartSplitOrderResult(
        items=item_results,
        total_local_only_inr=round(total_local_only, 2),
        total_online_only_inr=round(total_online_only, 2),
        total_split_order_inr=round(total_split_order, 2),
        total_savings_vs_local_only=total_savings_vs_local,
        total_savings_vs_online_only=total_savings_vs_online,
        recommended_strategy=recommended,
    )


class SplitOrderRequest(BaseModel):
    """Request model for the smart split-order endpoint."""
    items: list[BasketQueryItem] = Field(min_length=1)
    local_bridge_days: int = Field(default=2, ge=0, le=14)
    pincode: str | None = None
    confirmed_days: int | None = Field(default=None, ge=1)


def compare_split_order_prices(payload: SplitOrderRequest) -> dict:
    """
    Sync wrapper to calculate smart split-order optimization.
    Converts BasketQueryItem to RxLineInput and calls calculate_smart_split_order.
    """
    # Convert to RxLineInput format
    rx_items = []
    for item in payload.items:
        rx_items.append(RxLineInput(
            salt_composition=item.salt_composition,
            brand_name=item.salt_composition,  # Use salt as brand for basket items
            dosage_strength=item.dosage_strength,
            frequency_en=item.frequency_en,
            duration_days=item.prescribed_days or item.confirmed_days or payload.confirmed_days or 1,
            confirmed_days=item.confirmed_days or payload.confirmed_days,
        ))

    issued_at = datetime.now(timezone.utc).replace(tzinfo=None)
    result = calculate_smart_split_order(
        items=rx_items,
        issued_at=issued_at,
        local_bridge_days=payload.local_bridge_days,
        confirmed_days_override=payload.confirmed_days,
    )

    return {
        "recommended_strategy": result.recommended_strategy,
        "total_local_only_inr": result.total_local_only_inr,
        "total_online_only_inr": result.total_online_only_inr,
        "total_split_order_inr": result.total_split_order_inr,
        "total_savings_vs_local_only_inr": result.total_savings_vs_local_only,
        "total_savings_vs_online_only_inr": result.total_savings_vs_online_only,
        "items": [
            {
                "salt_composition": it.salt_composition,
                "dosage_strength": it.dosage_strength,
                "canonical_salt_key": it.canonical_salt_key,
                "total_required_units": it.total_required_units,
                "local_bridge_units": it.local_bridge_units,
                "online_units": it.online_units,
                "local_packs": it.local_packs,
                "online_packs": it.online_packs,
                "local_total_inr": it.local_total_inr,
                "online_total_inr": it.online_total_inr,
                "combined_total_inr": it.combined_total_inr,
                "best_local_platform": it.best_local_platform,
                "best_online_platform": it.best_online_platform,
                "savings_vs_local_only_inr": it.savings_vs_local_only,
                "savings_vs_online_only_inr": it.savings_vs_online_only,
            }
            for it in result.items
        ],
    }
