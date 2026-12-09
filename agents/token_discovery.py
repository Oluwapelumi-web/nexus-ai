from datetime import datetime, timezone
import math
from typing import Any

import httpx


BASE_URL = "https://api.dexscreener.com"
CHAIN = "solana"
TIMEOUT = 15.0
MAX_TOKENS_PER_REQUEST = 30


class TokenDiscoveryError(Exception):
    """Raised when token discovery fails."""


class TokenDiscoveryAgent:
    """Discovers and normalizes Solana market data from DexScreener."""

    def __init__(self, timeout: float = TIMEOUT):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("Timeout must be a positive number.")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Timeout must be a positive finite number.")
        self.timeout = float(timeout)

    @staticmethod
    def _number(value: Any, field: str, *, required: bool = False):
        if value is None and not required:
            return None
        if isinstance(value, bool):
            raise TokenDiscoveryError(f"Invalid numeric field: {field}")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise TokenDiscoveryError(f"Invalid numeric field: {field}")
        if not math.isfinite(number):
            raise TokenDiscoveryError(f"Non-finite numeric field: {field}")
        return number

    @staticmethod
    def _mapping(value):
        return value if isinstance(value, dict) else {}

    def _get(self, endpoint: str) -> Any:
        try:
            response = httpx.get(
                f"{BASE_URL}{endpoint}",
                timeout=self.timeout,
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TokenDiscoveryError(
                f"Market data request failed: {exc}"
            ) from exc

    def get_latest_solana_profiles(self) -> list[dict]:
        data = self._get("/token-profiles/latest/v1")
        if not isinstance(data, list):
            raise TokenDiscoveryError("Unexpected token profile response.")

        return [
            item for item in data
            if isinstance(item, dict)
            and item.get("chainId") == CHAIN
            and isinstance(item.get("tokenAddress"), str)
            and item["tokenAddress"].strip()
        ]

    def get_token_pairs(self, addresses: list[str]) -> list[dict]:
        if not isinstance(addresses, list):
            raise TokenDiscoveryError("Token addresses must be a list.")

        clean = list(dict.fromkeys(
            address.strip()
            for address in addresses
            if isinstance(address, str) and address.strip()
        ))
        results = []

        for start in range(0, len(clean), MAX_TOKENS_PER_REQUEST):
            batch = clean[start:start + MAX_TOKENS_PER_REQUEST]
            endpoint = f"/tokens/v1/{CHAIN}/" + ",".join(batch)
            data = self._get(endpoint)

            if not isinstance(data, list):
                raise TokenDiscoveryError("Unexpected token pair response.")

            results.extend(item for item in data if isinstance(item, dict))

        return results

    @classmethod
    def validate_pair(cls, pair: dict) -> bool:
        if not isinstance(pair, dict) or pair.get("chainId") != CHAIN:
            return False

        base = pair.get("baseToken")
        quote = pair.get("quoteToken")
        liquidity = pair.get("liquidity")

        if not isinstance(base, dict) or not isinstance(quote, dict):
            return False
        if not isinstance(liquidity, dict):
            return False

        required_strings = (
            base.get("address"),
            base.get("symbol"),
            quote.get("address"),
            quote.get("symbol"),
            pair.get("pairAddress"),
        )
        if any(not isinstance(item, str) or not item.strip()
               for item in required_strings):
            return False

        try:
            price = cls._number(pair.get("priceUsd"), "priceUsd", required=True)
            liquidity_usd = cls._number(
                liquidity.get("usd"), "liquidity.usd", required=True
            )
            volume = cls._number(
                cls._mapping(pair.get("volume")).get("h24"),
                "volume.h24",
            )
            if price <= 0 or liquidity_usd < 0:
                return False
            if volume is not None and volume < 0:
                return False
        except TokenDiscoveryError:
            return False

        return True

    @classmethod
    def normalize_pair(cls, pair: dict) -> dict:
        if not cls.validate_pair(pair):
            raise TokenDiscoveryError("Cannot normalize an invalid Solana pair.")

        base = pair["baseToken"]
        quote = pair["quoteToken"]
        liquidity = pair["liquidity"]
        volume = cls._mapping(pair.get("volume"))
        price_change = cls._mapping(pair.get("priceChange"))
        transactions = cls._mapping(pair.get("txns"))
        tx_1h = cls._mapping(transactions.get("h1"))
        tx_24h = cls._mapping(transactions.get("h24"))

        def optional_number(value, field):
            try:
                return cls._number(value, field)
            except TokenDiscoveryError:
                return None

        def optional_count(value):
            number = optional_number(value, "transaction_count")
            if number is None or number < 0 or not number.is_integer():
                return None
            return int(number)

        return {
            "chain": CHAIN,
            "dex": pair.get("dexId"),
            "pair_address": pair.get("pairAddress"),
            "token_address": base["address"],
            "token_name": base.get("name"),
            "token_symbol": base["symbol"],
            "quote_symbol": quote["symbol"],
            "quote_address": quote["address"],
            "price_usd": cls._number(pair["priceUsd"], "priceUsd", required=True),
            "liquidity_usd": cls._number(
                liquidity["usd"], "liquidity.usd", required=True
            ),
            "volume_24h_usd": optional_number(
                volume.get("h24"), "volume.h24"
            ),
            "market_cap": optional_number(
                pair.get("marketCap"), "marketCap"
            ),
            "pair_created_at": pair.get("pairCreatedAt"),
            "source_url": pair.get("url"),
            "price_change_1h_pct": optional_number(
                price_change.get("h1"), "priceChange.h1"
            ),
            "price_change_6h_pct": optional_number(
                price_change.get("h6"), "priceChange.h6"
            ),
            "price_change_24h_pct": optional_number(
                price_change.get("h24"), "priceChange.h24"
            ),
            "buys_1h": optional_count(tx_1h.get("buys")),
            "sells_1h": optional_count(tx_1h.get("sells")),
            "buys_24h": optional_count(tx_24h.get("buys")),
            "sells_24h": optional_count(tx_24h.get("sells")),
            "source": "DexScreener",
            # This is ingestion time, NOT a claimed provider observation time.
            "received_at": datetime.now(timezone.utc).isoformat(),
            "source_observed_at": None,
            "source_timestamp_available": False,
            "discovery_status": "requires_risk_assessment",
            # Retain the provider payload for later audit/debugging.
            "source_payload": pair.copy(),
        }

    def discover(self) -> list[dict]:
        profiles = self.get_latest_solana_profiles()
        addresses = list(dict.fromkeys(
            profile["tokenAddress"] for profile in profiles
        ))
        if not addresses:
            return []

        pairs = self.get_token_pairs(addresses)
        normalized = []
        seen_pairs = set()

        for pair in pairs:
            if not self.validate_pair(pair):
                continue
            pair_address = pair["pairAddress"]
            if pair_address in seen_pairs:
                continue
            seen_pairs.add(pair_address)
            normalized.append(self.normalize_pair(pair))

        return normalized
