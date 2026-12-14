from datetime import datetime, timezone
import math
from typing import Any

import httpx


BASE_URL = "https://api.dexscreener.com"
CHAIN = "solana"
TIMEOUT = 15.0
MAX_DISCOVERY_TOKENS = 10


class TokenDiscoveryError(Exception):
    """Raised when token discovery fails."""


class TokenDiscoveryAgent:
    """Discovers and normalizes Solana market data from DexScreener."""

    def __init__(self, timeout: float = TIMEOUT, max_tokens: int = MAX_DISCOVERY_TOKENS):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("Timeout must be a positive number.")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Timeout must be a positive finite number.")
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("Maximum discovery token count must be a positive integer.")
        self.timeout = float(timeout)
        self.max_tokens = max_tokens
        self.last_discovery_scope = None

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

        for address in clean:
            endpoint = f"/token-pairs/v1/{CHAIN}/{address}"
            data = self._get(endpoint)

            if not isinstance(data, list):
                raise TokenDiscoveryError("Unexpected token pair response.")

            if any(not isinstance(item, dict) for item in data):
                raise TokenDiscoveryError("Malformed token pair response.")

            for item in data:
                # Keep provider records intact while associating the exact mint
                # whose dedicated endpoint returned this pool.
                results.append({**item, "_requested_token_address": address})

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

        requested_address = pair.get("_requested_token_address")
        base_matches = requested_address in (None, base["address"])
        quote_matches = requested_address == quote["address"]
        if requested_address is not None and not (base_matches or quote_matches):
            raise TokenDiscoveryError(
                "Pair does not contain the requested Solana token."
            )
        token = quote if quote_matches else base
        return {
            "chain": CHAIN,
            "dex": pair.get("dexId"),
            "pair_address": pair.get("pairAddress"),
            "token_address": requested_address or base["address"],
            "token_name": token.get("name"),
            "token_symbol": token["symbol"],
            "token_side": "quote" if quote_matches else "base",
            "quote_symbol": quote["symbol"],
            "quote_address": quote["address"],
            # DexScreener priceUsd is the base token's USD price. Do not
            # report it as the requested mint's price when that mint is quote.
            "price_usd": (
                cls._number(pair["priceUsd"], "priceUsd", required=True)
                if not quote_matches else None
            ),
            "base_price_usd": cls._number(
                pair["priceUsd"], "priceUsd", required=True
            ),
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
            "source_payload": {
                key: value for key, value in pair.items()
                if key != "_requested_token_address"
            },
        }

    def discover(self) -> list[dict]:
        profiles = self.get_latest_solana_profiles()
        addresses = list(dict.fromkeys(
            profile["tokenAddress"] for profile in profiles
        ))
        requested_addresses = addresses[:self.max_tokens]
        self.last_discovery_scope = {
            "profile_count": len(addresses),
            "requested_token_count": len(requested_addresses),
            "request_limit": self.max_tokens,
            "truncated": len(addresses) > len(requested_addresses),
        }
        if not addresses:
            return []

        # Fetch each mint independently so one provider failure does not erase
        # valid pools already returned for other requested mints.
        pairs = []
        token_pair_failures = {}
        for address in requested_addresses:
            try:
                pairs.extend(self.get_token_pairs([address]))
            except TokenDiscoveryError as exc:
                token_pair_failures[address] = {
                    "status": "UNAVAILABLE",
                    "reason": f"Pool discovery failed ({type(exc).__name__}).",
                }
        self.last_discovery_scope["token_pair_failures"] = token_pair_failures
        inventories = {}
        for pair in pairs:
            requested = pair.get("_requested_token_address")
            if not isinstance(requested, str) or not requested:
                continue
            if not self.validate_pair(pair):
                continue
            if requested not in (pair["baseToken"]["address"], pair["quoteToken"]["address"]):
                continue
            inventories.setdefault(requested, {})[pair["pairAddress"]] = (
                self.normalize_pair({**pair, "_requested_token_address": requested})
            )

        return [
            {
                "token_address": address,
                "pool_inventory": {
                    "source": "DexScreener",
                    "coverage": "dexscreener_indexed_pools_only",
                    "coverage_complete": False,
                    "token_address": address,
                    "pools": list(pool_map.values()),
                },
                "discovery_scope": self.last_discovery_scope,
                **({
                    "discovery_status": "PARTIAL",
                    "discovery_error": token_pair_failures[address]["reason"],
                } if address in token_pair_failures else {}),
            }
            for address, pool_map in (
                (address, inventories.get(address, {}))
                for address in requested_addresses
                if address in inventories or address in token_pair_failures
            )
        ]
