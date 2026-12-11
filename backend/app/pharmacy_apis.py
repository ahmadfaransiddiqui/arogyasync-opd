"""
Real Pharmacy API Integrations for ArogyaSync OPD

Implements clients for:
- 1mg (Tata 1mg)
- PharmEasy
- Apollo Pharmacy

All clients follow a common interface with graceful fallback to mock data.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel

logger = logging.getLogger(__name__)


# =====================================================================
# Data Models
# =====================================================================

@dataclass
class PharmacyQuote:
    """Quote from a pharmacy platform."""
    platform_name: str
    platform_channel: str  # ONLINE, LOCAL_PHARMACY, GENERIC_STORE
    canonical_salt_key: str
    brand_name: str
    dosage_strength: str
    required_units: int
    unit_price_inr: float
    delivery_fee_inr: float
    total_line_inr: float
    in_stock: bool
    delivery_days: int
    pack_size: int
    packs_needed: int
    metadata: dict[str, Any] | None = None


@dataclass
class PharmacySearchResult:
    """Result from searching a pharmacy platform."""
    platform_name: str
    items: list[PharmacyQuote]
    search_time_ms: float
    error: str | None = None


class PharmacyConfig(BaseModel):
    """Configuration for a pharmacy API."""
    api_key: str | None = None
    api_secret: str | None = None
    base_url: str
    timeout_seconds: float = 10.0
    rate_limit_per_minute: int = 60
    enabled: bool = True


# =====================================================================
# Rate Limiter
# =====================================================================

class TokenBucketRateLimiter:
    """Token bucket rate limiter for API calls."""

    def __init__(self, rate_per_minute: int):
        self.rate = rate_per_minute / 60.0  # tokens per second
        self.tokens = float(rate_per_minute)
        self.last_update = time.monotonic()

    async def acquire(self):
        while True:
            now = time.monotonic()
            elapsed = now - self.last_update
            self.tokens = min(float(self.rate * 60), self.tokens + elapsed * self.rate)
            self.last_update = now

            if self.tokens >= 1:
                self.tokens -= 1
                return

            # Wait for next token
            await asyncio.sleep(0.1)


# =====================================================================
# Base Pharmacy Client
# =====================================================================

class BasePharmacyClient(ABC):
    """Abstract base class for pharmacy API clients."""

    def __init__(self, config: PharmacyConfig):
        self.config = config
        self.client: httpx.AsyncClient | None = None
        self.rate_limiter = TokenBucketRateLimiter(config.rate_limit_per_minute)
        self._mock_mode = not config.enabled or not config.api_key

    async def __aenter__(self):
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.config.timeout_seconds),
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.client:
            await self.client.aclose()
            self.client = None

    @abstractmethod
    async def search_medicine(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        pincode: str | None = None,
    ) -> list[PharmacyQuote]:
        """Search for medicine and return quotes."""
        pass

    @abstractmethod
    def _get_mock_quote(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        canonical_key: str,
    ) -> PharmacyQuote:
        """Generate a deterministic mock quote when API unavailable."""
        pass

    def _make_canonical_key(self, salt: str, strength: str) -> str:
        """Create canonical key for caching/deduplication."""
        raw = salt.strip().lower()
        parts = [p.strip() for p in raw.split("+") if p.strip()]
        parts.sort()
        strength_clean = strength.strip().lower().replace(" ", "")
        joined = " + ".join(parts) if parts else "unknown_salt"
        return f"{joined} ({strength_clean})" if strength_clean else joined

    def _deterministic_price(self, platform: str, canonical_key: str, base: float = 2.5, spread: float = 20.0) -> float:
        """Generate deterministic price from hash."""
        digest = hashlib.sha256(f"{platform}:{canonical_key}".encode()).hexdigest()
        return round(base + (int(digest[:4], 16) % int(spread * 100)) / 100.0, 2)

    def _deterministic_pack_size(self, platform: str, canonical_key: str) -> int:
        """Generate deterministic pack size."""
        digest = hashlib.sha256(f"{platform}:{canonical_key}:pack".encode()).hexdigest()
        pack_options = [10, 14, 15, 20, 30, 60]
        return pack_options[int(digest[:2], 16) % len(pack_options)]

    def _deterministic_stock(self, platform: str, canonical_key: str) -> bool:
        """Generate deterministic stock status (90% in stock)."""
        digest = hashlib.sha256(f"{platform}:{canonical_key}:stock".encode()).hexdigest()
        return (int(digest[:2], 16) % 10) != 0  # 90% in stock


# =====================================================================
# 1mg (Tata 1mg) Client
# =====================================================================

class OneMgClient(BasePharmacyClient):
    """Client for 1mg (Tata 1mg) API."""

    def __init__(self, config: PharmacyConfig | None = None):
        if config is None:
            config = PharmacyConfig(
                api_key=os.getenv("ONEMG_API_KEY"),
                api_secret=os.getenv("ONEMG_API_SECRET"),
                base_url="https://api.1mg.com/v2",
                enabled=bool(os.getenv("ONEMG_API_KEY")),
            )
        super().__init__(config)
        self.platform_name = "Tata 1mg"
        self.platform_channel = "ONLINE"

    async def search_medicine(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        pincode: str | None = None,
    ) -> list[PharmacyQuote]:
        if self._mock_mode:
            return [self._get_mock_quote(salt_composition, dosage_strength, quantity, self._make_canonical_key(salt_composition, dosage_strength))]

        await self.rate_limiter.acquire()

        try:
            canonical_key = self._make_canonical_key(salt_composition, dosage_strength)

            # Build search query
            query = f"{salt_composition} {dosage_strength}".strip()
            params = {
                "q": query,
                "limit": 10,
            }
            if pincode:
                params["pincode"] = pincode

            headers = {
                "Authorization": f"Bearer {self.config.api_key}",
                "Content-Type": "application/json",
            }

            response = await self.client.get(
                f"{self.config.base_url}/search",
                params=params,
                headers=headers,
            )

            if response.status_code == 429:
                logger.warning("1mg rate limited, using mock data")
                return [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

            response.raise_for_status()
            data = response.json()

            # Parse 1mg response format
            quotes = []
            for item in data.get("results", [])[:5]:  # Top 5 results
                price = float(item.get("price", 0))
                if price <= 0:
                    continue

                pack_size = item.get("pack_size", self._deterministic_pack_size(self.platform_name, canonical_key))
                packs_needed = -(-quantity // pack_size)  # Ceiling division
                total_price = round(price * packs_needed, 2)
                delivery_fee = float(item.get("delivery_fee", 25.0))
                delivery_days = item.get("delivery_days", 2)

                quotes.append(PharmacyQuote(
                    platform_name=self.platform_name,
                    platform_channel=self.platform_channel,
                    canonical_salt_key=canonical_key,
                    brand_name=item.get("brand_name", salt_composition),
                    dosage_strength=dosage_strength,
                    required_units=quantity,
                    unit_price_inr=round(price, 2),
                    delivery_fee_inr=delivery_fee,
                    total_line_inr=round(total_price + delivery_fee, 2),
                    in_stock=item.get("in_stock", True),
                    delivery_days=delivery_days,
                    pack_size=pack_size,
                    packs_needed=packs_needed,
                    metadata={"source": "api", "item_id": item.get("id")},
                ))

            return quotes if quotes else [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

        except Exception as e:
            logger.warning(f"1mg API error: {e}, falling back to mock")
            canonical_key = self._make_canonical_key(salt_composition, dosage_strength)
            return [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

    def _get_mock_quote(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        canonical_key: str,
    ) -> PharmacyQuote:
        unit_price = self._deterministic_price(self.platform_name, canonical_key, base=3.0, spread=15.0)
        pack_size = self._deterministic_pack_size(self.platform_name, canonical_key)
        packs_needed = -(-quantity // pack_size)
        delivery_fee = 25.0
        delivery_days = 2
        in_stock = self._deterministic_stock(self.platform_name, canonical_key)

        return PharmacyQuote(
            platform_name=self.platform_name,
            platform_channel=self.platform_channel,
            canonical_salt_key=canonical_key,
            brand_name=salt_composition,
            dosage_strength=dosage_strength,
            required_units=quantity,
            unit_price_inr=unit_price,
            delivery_fee_inr=delivery_fee,
            total_line_inr=round(unit_price * packs_needed + delivery_fee, 2),
            in_stock=in_stock,
            delivery_days=delivery_days,
            pack_size=pack_size,
            packs_needed=packs_needed,
            metadata={"source": "mock"},
        )


# =====================================================================
# PharmEasy Client
# =====================================================================

class PharmEasyClient(BasePharmacyClient):
    """Client for PharmEasy API."""

    def __init__(self, config: PharmacyConfig | None = None):
        if config is None:
            config = PharmacyConfig(
                api_key=os.getenv("PHARMEASY_API_KEY"),
                api_secret=os.getenv("PHARMEASY_API_SECRET"),
                base_url="https://api.pharmeasy.in/v3",
                enabled=bool(os.getenv("PHARMEASY_API_KEY")),
            )
        super().__init__(config)
        self.platform_name = "PharmEasy"
        self.platform_channel = "ONLINE"

    async def search_medicine(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        pincode: str | None = None,
    ) -> list[PharmacyQuote]:
        if self._mock_mode:
            return [self._get_mock_quote(salt_composition, dosage_strength, quantity, self._make_canonical_key(salt_composition, dosage_strength))]

        await self.rate_limiter.acquire()

        try:
            canonical_key = self._make_canonical_key(salt_composition, dosage_strength)

            query = f"{salt_composition} {dosage_strength}".strip()
            params = {
                "search": query,
                "page_size": 10,
            }
            if pincode:
                params["pincode"] = pincode

            headers = {
                "Authorization": f"Bearer {self.config.api_key}",
                "x-api-key": self.config.api_key,
            }

            response = await self.client.get(
                f"{self.config.base_url}/products/search",
                params=params,
                headers=headers,
            )

            if response.status_code == 429:
                logger.warning("PharmEasy rate limited, using mock data")
                return [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

            response.raise_for_status()
            data = response.json()

            quotes = []
            for item in data.get("data", {}).get("products", [])[:5]:
                price = float(item.get("sale_price", 0))
                if price <= 0:
                    continue

                pack_size = item.get("quantity", self._deterministic_pack_size(self.platform_name, canonical_key))
                # PharmEasy often returns price per pack, not per unit
                unit_price = price / pack_size if pack_size > 0 else price
                packs_needed = -(-quantity // pack_size)
                total_price = round(unit_price * packs_needed, 2)
                delivery_fee = float(item.get("delivery_charges", 30.0))
                delivery_days = item.get("estimated_delivery_days", 2)

                quotes.append(PharmacyQuote(
                    platform_name=self.platform_name,
                    platform_channel=self.platform_channel,
                    canonical_salt_key=canonical_key,
                    brand_name=item.get("name", salt_composition),
                    dosage_strength=dosage_strength,
                    required_units=quantity,
                    unit_price_inr=round(unit_price, 2),
                    delivery_fee_inr=delivery_fee,
                    total_line_inr=round(total_price + delivery_fee, 2),
                    in_stock=item.get("availability", "IN_STOCK") == "IN_STOCK",
                    delivery_days=delivery_days,
                    pack_size=pack_size,
                    packs_needed=packs_needed,
                    metadata={"source": "api", "product_id": item.get("id")},
                ))

            return quotes if quotes else [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

        except Exception as e:
            logger.warning(f"PharmEasy API error: {e}, falling back to mock")
            canonical_key = self._make_canonical_key(salt_composition, dosage_strength)
            return [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

    def _get_mock_quote(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        canonical_key: str,
    ) -> PharmacyQuote:
        unit_price = self._deterministic_price(self.platform_name, canonical_key, base=3.2, spread=18.0)
        pack_size = self._deterministic_pack_size(self.platform_name, canonical_key)
        packs_needed = -(-quantity // pack_size)
        delivery_fee = 30.0
        delivery_days = 2
        in_stock = self._deterministic_stock(self.platform_name, canonical_key)

        return PharmacyQuote(
            platform_name=self.platform_name,
            platform_channel=self.platform_channel,
            canonical_salt_key=canonical_key,
            brand_name=salt_composition,
            dosage_strength=dosage_strength,
            required_units=quantity,
            unit_price_inr=unit_price,
            delivery_fee_inr=delivery_fee,
            total_line_inr=round(unit_price * packs_needed + delivery_fee, 2),
            in_stock=in_stock,
            delivery_days=delivery_days,
            pack_size=pack_size,
            packs_needed=packs_needed,
            metadata={"source": "mock"},
        )


# =====================================================================
# Apollo Pharmacy Client
# =====================================================================

class ApolloPharmacyClient(BasePharmacyClient):
    """Client for Apollo Pharmacy API."""

    def __init__(self, config: PharmacyConfig | None = None):
        if config is None:
            config = PharmacyConfig(
                api_key=os.getenv("APOLLO_API_KEY"),
                api_secret=os.getenv("APOLLO_API_SECRET"),
                base_url="https://api.apollopharmacy.in/v1",
                enabled=bool(os.getenv("APOLLO_API_KEY")),
            )
        super().__init__(config)
        self.platform_name = "Apollo Pharmacy"
        self.platform_channel = "ONLINE"

    async def search_medicine(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        pincode: str | None = None,
    ) -> list[PharmacyQuote]:
        if self._mock_mode:
            return [self._get_mock_quote(salt_composition, dosage_strength, quantity, self._make_canonical_key(salt_composition, dosage_strength))]

        await self.rate_limiter.acquire()

        try:
            canonical_key = self._make_canonical_key(salt_composition, dosage_strength)

            query = f"{salt_composition} {dosage_strength}".strip()
            params = {
                "query": query,
                "limit": 10,
            }
            if pincode:
                params["pincode"] = pincode

            headers = {
                "Authorization": f"Bearer {self.config.api_key}",
                "Accept": "application/json",
            }

            response = await self.client.get(
                f"{self.config.base_url}/search",
                params=params,
                headers=headers,
            )

            if response.status_code == 429:
                logger.warning("Apollo Pharmacy rate limited, using mock data")
                return [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

            response.raise_for_status()
            data = response.json()

            quotes = []
            for item in data.get("products", [])[:5]:
                price = float(item.get("mrp", 0))
                discount = float(item.get("discount_percent", 0))
                sale_price = price * (1 - discount / 100)
                if sale_price <= 0:
                    continue

                pack_size = item.get("pack_size", self._deterministic_pack_size(self.platform_name, canonical_key))
                unit_price = sale_price / pack_size if pack_size > 0 else sale_price
                packs_needed = -(-quantity // pack_size)
                total_price = round(unit_price * packs_needed, 2)
                delivery_fee = float(item.get("delivery_fee", 35.0))
                delivery_days = item.get("delivery_days", 1)  # Apollo often faster

                quotes.append(PharmacyQuote(
                    platform_name=self.platform_name,
                    platform_channel=self.platform_channel,
                    canonical_salt_key=canonical_key,
                    brand_name=item.get("brand", salt_composition),
                    dosage_strength=dosage_strength,
                    required_units=quantity,
                    unit_price_inr=round(unit_price, 2),
                    delivery_fee_inr=delivery_fee,
                    total_line_inr=round(total_price + delivery_fee, 2),
                    in_stock=item.get("stock_status") == "IN_STOCK",
                    delivery_days=delivery_days,
                    pack_size=pack_size,
                    packs_needed=packs_needed,
                    metadata={"source": "api", "product_id": item.get("id")},
                ))

            return quotes if quotes else [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

        except Exception as e:
            logger.warning(f"Apollo Pharmacy API error: {e}, falling back to mock")
            canonical_key = self._make_canonical_key(salt_composition, dosage_strength)
            return [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

    def _get_mock_quote(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        canonical_key: str,
    ) -> PharmacyQuote:
        unit_price = self._deterministic_price(self.platform_name, canonical_key, base=3.5, spread=20.0)
        pack_size = self._deterministic_pack_size(self.platform_name, canonical_key)
        packs_needed = -(-quantity // pack_size)
        delivery_fee = 35.0
        delivery_days = 1
        in_stock = self._deterministic_stock(self.platform_name, canonical_key)

        return PharmacyQuote(
            platform_name=self.platform_name,
            platform_channel=self.platform_channel,
            canonical_salt_key=canonical_key,
            brand_name=salt_composition,
            dosage_strength=dosage_strength,
            required_units=quantity,
            unit_price_inr=unit_price,
            delivery_fee_inr=delivery_fee,
            total_line_inr=round(unit_price * packs_needed + delivery_fee, 2),
            in_stock=in_stock,
            delivery_days=delivery_days,
            pack_size=pack_size,
            packs_needed=packs_needed,
            metadata={"source": "mock"},
        )


# =====================================================================
# Local Pharmacy / Generic Store Clients (Mock)
# =====================================================================

class LocalPharmacyClient(BasePharmacyClient):
    """Mock client for local pharmacy (Day-0 pickup)."""

    def __init__(self):
        config = PharmacyConfig(
            base_url="local",
            enabled=True,
        )
        super().__init__(config)
        self.platform_name = "Local Pharmacy (Day-0)"
        self.platform_channel = "LOCAL_PHARMACY"

    async def search_medicine(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        pincode: str | None = None,
    ) -> list[PharmacyQuote]:
        canonical_key = self._make_canonical_key(salt_composition, dosage_strength)
        return [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

    def _get_mock_quote(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        canonical_key: str,
    ) -> PharmacyQuote:
        unit_price = self._deterministic_price(self.platform_name, canonical_key, base=4.0, spread=10.0)
        pack_size = self._deterministic_pack_size(self.platform_name, canonical_key)
        packs_needed = -(-quantity // pack_size)

        return PharmacyQuote(
            platform_name=self.platform_name,
            platform_channel=self.platform_channel,
            canonical_salt_key=canonical_key,
            brand_name=salt_composition,
            dosage_strength=dosage_strength,
            required_units=quantity,
            unit_price_inr=unit_price,
            delivery_fee_inr=0.0,
            total_line_inr=round(unit_price * packs_needed, 2),
            in_stock=True,  # Local pharmacy assumed in stock
            delivery_days=0,
            pack_size=pack_size,
            packs_needed=packs_needed,
            metadata={"source": "mock", "note": "Day-0 pickup"},
        )


class JanAushadhiClient(BasePharmacyClient):
    """Mock client for JanAushadhi Kendra (generic store)."""

    def __init__(self):
        config = PharmacyConfig(
            base_url="janaushadhi",
            enabled=True,
        )
        super().__init__(config)
        self.platform_name = "JanAushadhi Kendra"
        self.platform_channel = "GENERIC_STORE"

    async def search_medicine(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        pincode: str | None = None,
    ) -> list[PharmacyQuote]:
        canonical_key = self._make_canonical_key(salt_composition, dosage_strength)
        return [self._get_mock_quote(salt_composition, dosage_strength, quantity, canonical_key)]

    def _get_mock_quote(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
        canonical_key: str,
    ) -> PharmacyQuote:
        unit_price = self._deterministic_price(self.platform_name, canonical_key, base=1.5, spread=8.0)
        pack_size = self._deterministic_pack_size(self.platform_name, canonical_key)
        packs_needed = -(-quantity // pack_size)

        return PharmacyQuote(
            platform_name=self.platform_name,
            platform_channel=self.platform_channel,
            canonical_salt_key=canonical_key,
            brand_name=f"Generic {salt_composition}",
            dosage_strength=dosage_strength,
            required_units=quantity,
            unit_price_inr=unit_price,
            delivery_fee_inr=0.0,
            total_line_inr=round(unit_price * packs_needed, 2),
            in_stock=True,
            delivery_days=1,
            pack_size=pack_size,
            packs_needed=packs_needed,
            metadata={"source": "mock", "note": "Government generic store"},
        )


# =====================================================================
# Pharmacy Aggregator
# =====================================================================

class PharmacyAggregator:
    """Aggregates quotes from multiple pharmacy platforms."""

    def __init__(self, pincode: str | None = None):
        self.pincode = pincode
        self._clients: dict[str, BasePharmacyClient] = {}
        self._initialized = False

    async def __aenter__(self):
        # Initialize all clients
        self._clients = {
            "onemg": OneMgClient(),
            "pharmeasy": PharmEasyClient(),
            "apollo": ApolloPharmacyClient(),
            "local": LocalPharmacyClient(),
            "janaushadhi": JanAushadhiClient(),
        }

        # Enter async context for all clients
        for client in self._clients.values():
            await client.__aenter__()

        self._initialized = True
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        for client in self._clients.values():
            await client.__aexit__(exc_type, exc_val, exc_tb)
        self._initialized = False

    async def get_all_quotes(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
    ) -> dict[str, list[PharmacyQuote]]:
        """Get quotes from all pharmacy platforms concurrently."""
        if not self._initialized:
            raise RuntimeError("PharmacyAggregator not initialized. Use async context manager.")

        tasks = {
            name: client.search_medicine(salt_composition, dosage_strength, quantity, self.pincode)
            for name, client in self._clients.items()
        }

        results = await asyncio.gather(*tasks.values(), return_exceptions=True)

        return {
            name: result if not isinstance(result, Exception) else []
            for name, result in zip(tasks.keys(), results)
        }

    async def get_best_quotes(
        self,
        salt_composition: str,
        dosage_strength: str,
        quantity: int,
    ) -> list[PharmacyQuote]:
        """Get best quote from each platform."""
        all_quotes = await self.get_all_quotes(salt_composition, dosage_strength, quantity)
        best_quotes = []

        for platform, quotes in all_quotes.items():
            if quotes:
                # Sort by total price, prefer in-stock
                in_stock = [q for q in quotes if q.in_stock]
                candidates = in_stock if in_stock else quotes
                best = min(candidates, key=lambda q: q.total_line_inr)
                best_quotes.append(best)

        return best_quotes


# =====================================================================
# Convenience Functions
# =====================================================================

async def fetch_real_pharmacy_prices(
    items: list[dict],  # [{"salt": "...", "strength": "...", "qty": N}, ...]
    pincode: str | None = None,
) -> dict:
    """
    Fetch real prices from all pharmacy APIs for a basket of items.

    Returns:
        {
            "items": [
                {
                    "salt_composition": "...",
                    "dosage_strength": "...",
                    "quantity": N,
                    "quotes": [
                        {"platform": "...", "unit_price": ..., "total": ..., "in_stock": ..., "delivery_days": ...},
                        ...
                    ]
                },
                ...
            ],
            "platform_totals": {"Platform Name": total_inr, ...},
            "best_platform": "...",
            "best_total": ...,
        }
    """
    async with PharmacyAggregator(pincode) as aggregator:
        all_item_quotes = []
        platform_totals: dict[str, float] = {}

        for item in items:
            salt = item["salt"]
            strength = item.get("strength", "")
            qty = item.get("quantity", 1)

            quotes = await aggregator.get_best_quotes(salt, strength, qty)

            item_quotes = []
            for q in quotes:
                item_quotes.append({
                    "platform": q.platform_name,
                    "channel": q.platform_channel,
                    "unit_price_inr": q.unit_price_inr,
                    "total_line_inr": q.total_line_inr,
                    "in_stock": q.in_stock,
                    "delivery_days": q.delivery_days,
                    "pack_size": q.pack_size,
                    "packs_needed": q.packs_needed,
                    "source": q.metadata.get("source", "unknown") if q.metadata else "unknown",
                })

                # Accumulate platform totals
                platform_totals[q.platform_name] = platform_totals.get(q.platform_name, 0) + q.total_line_inr

            all_item_quotes.append({
                "salt_composition": salt,
                "dosage_strength": strength,
                "quantity": qty,
                "quotes": item_quotes,
            })

        # Round platform totals
        platform_totals = {k: round(v, 2) for k, v in platform_totals.items()}

        if platform_totals:
            best_platform = min(platform_totals, key=platform_totals.get)
            best_total = platform_totals[best_platform]
            highest_total = max(platform_totals.values())
            estimated_savings = round(highest_total - best_total, 2)
        else:
            best_platform = None
            best_total = None
            highest_total = None
            estimated_savings = 0.0

        return {
            "items": all_item_quotes,
            "platform_totals_inr": platform_totals,
            "best_platform": best_platform,
            "best_total_inr": best_total,
            "highest_total_inr": highest_total,
            "estimated_savings_inr": estimated_savings,
        }


# =====================================================================
# Configuration Helpers
# =====================================================================

def get_pharmacy_config() -> dict[str, bool]:
    """Check which pharmacy APIs are configured."""
    return {
        "onemg": bool(os.getenv("ONEMG_API_KEY")),
        "pharmeasy": bool(os.getenv("PHARMEASY_API_KEY")),
        "apollo": bool(os.getenv("APOLLO_API_KEY")),
    }


def create_mock_aggregator() -> PharmacyAggregator:
    """Create aggregator with all mock clients (for testing/dev)."""
    return PharmacyAggregator()