from pydantic import BaseModel, Field


class BasketQueryItem(BaseModel):
    salt_composition: str = Field(min_length=1, max_length=160)
    dosage_strength: str = Field(min_length=1, max_length=60)
    quantity_units: int = Field(default=10, ge=1)


class BasketCompareRequest(BaseModel):
    items: list[BasketQueryItem] = Field(min_length=1)


# Synthetic, non-copyrighted reference catalog keyed by normalized (salt, strength)
# Prices in INR per unit (tablet/capsule/dose) for local testing; swap with licensed catalog data in prod.
SYNTHETIC_SALT_CATALOG: dict[tuple[str, str], list[dict]] = {
    ("paracetamol", "650 mg"): [
        {"generic_option_id": "GEN-PCM-650-A", "source_tier": "Generic Option A", "unit_price_inr": 1.20, "pack_size": 15},
        {"generic_option_id": "GEN-PCM-650-B", "source_tier": "Generic Option B", "unit_price_inr": 1.85, "pack_size": 10},
        {"generic_option_id": "GEN-PCM-650-C", "source_tier": "Generic Option C", "unit_price_inr": 2.40, "pack_size": 10},
    ],
    ("amoxicillin", "500 mg"): [
        {"generic_option_id": "GEN-AMX-500-A", "source_tier": "Generic Option A", "unit_price_inr": 6.50, "pack_size": 10},
        {"generic_option_id": "GEN-AMX-500-B", "source_tier": "Generic Option B", "unit_price_inr": 8.90, "pack_size": 10},
        {"generic_option_id": "GEN-AMX-500-C", "source_tier": "Generic Option C", "unit_price_inr": 11.20, "pack_size": 15},
    ],
    ("metformin", "500 mg"): [
        {"generic_option_id": "GEN-MET-500-A", "source_tier": "Generic Option A", "unit_price_inr": 1.10, "pack_size": 20},
        {"generic_option_id": "GEN-MET-500-B", "source_tier": "Generic Option B", "unit_price_inr": 1.75, "pack_size": 15},
        {"generic_option_id": "GEN-MET-500-C", "source_tier": "Generic Option C", "unit_price_inr": 2.60, "pack_size": 15},
    ],
}


def normalize_key(salt: str, strength: str) -> tuple[str, str]:
    return (" ".join(salt.lower().split()), " ".join(strength.lower().split()))


def compare_basket_prices(request: BasketCompareRequest) -> dict:
    line_comparisons = []
    lowest_basket_total = 0.0
    highest_basket_total = 0.0

    for item in request.items:
        key = normalize_key(item.salt_composition, item.dosage_strength)
        candidates = SYNTHETIC_SALT_CATALOG.get(key, [])

        ranked = []
        for c in candidates:
            line_cost = round(c["unit_price_inr"] * item.quantity_units, 2)
            ranked.append({
                "generic_option_id": c["generic_option_id"],
                "source_tier": c["source_tier"],
                "unit_price_inr": c["unit_price_inr"],
                "pack_size": c["pack_size"],
                "estimated_cost_inr": line_cost,
            })

        ranked.sort(key=lambda x: x["estimated_cost_inr"])
        cheapest = ranked[0] if ranked else None
        priciest = ranked[-1] if ranked else None
        line_savings = round((priciest["estimated_cost_inr"] - cheapest["estimated_cost_inr"]), 2) if (cheapest and priciest) else 0.0

        if cheapest:
            lowest_basket_total += cheapest["estimated_cost_inr"]
        if priciest:
            highest_basket_total += priciest["estimated_cost_inr"]

        line_comparisons.append({
            "salt_composition": item.salt_composition,
            "dosage_strength": item.dosage_strength,
            "quantity_units": item.quantity_units,
            "matches_found": len(ranked),
            "cheapest_option": cheapest,
            "potential_line_savings_inr": line_savings,
            "all_options": ranked,
        })

    lowest_basket_total = round(lowest_basket_total, 2)
    highest_basket_total = round(highest_basket_total, 2)
    total_potential_savings = round(highest_basket_total - lowest_basket_total, 2)

    return {
        "currency": "INR",
        "lowest_basket_total_inr": lowest_basket_total,
        "highest_basket_total_inr": highest_basket_total,
        "total_potential_savings_inr": total_potential_savings,
        "items": line_comparisons,
    }
