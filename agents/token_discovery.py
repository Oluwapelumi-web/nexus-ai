from typing import Any

import httpx

BASE_URL = "https://api.dexscreener.com"
CHAIN = "solana"
TIMEOUT = 15.0
MAX_TOKENS_PER_REQUEST = 30

class TokenDiscoveryError(Exception):
    """Raised when token discovery fails."""

class TokenDiscoveryAgent:
    """Discovers Solana token market data from DexScreener."""

    def __init__(self, timeout: float = TIMEOUT):
        self.timeout = timeout
    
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
            raise TokenDiscoveryError(
                "Unexpected token profile response."
            )
    
        return [
            item
            for item in data
            if isinstance(item, dict)
            and item.get("chainId") == CHAIN
            and isinstance(item.get("tokenAddress"), str)
            and item["tokenAddress"].strip()
        ]
    
    def get_token_pairs(self, addresses: list[str]) -> list[dict]:
        results = []
    
        for start in range(0, len(addresses), MAX_TOKENS_PER_REQUEST):
            batch = addresses[start:start + MAX_TOKENS_PER_REQUEST]
            endpoint = f"/tokens/v1/{CHAIN}/" + ",".join(batch)
    
            data = self._get(endpoint)
    
            if not isinstance(data, list):
                raise TokenDiscoveryError(
                    "Unexpected token pair response."
                )
    
            results.extend(
                item for item in data if isinstance(item, dict)
            )
    
        return results
    
    @staticmethod
    def validate_pair(pair: dict) -> bool:
        base = pair.get("baseToken")
        quote = pair.get("quoteToken")
        liquidity = pair.get("liquidity")
    
        return (
            pair.get("chainId") == CHAIN
            and isinstance(base, dict)
            and isinstance(quote, dict)
            and bool(base.get("address"))
            and bool(base.get("symbol"))
            and isinstance(liquidity, dict)
        )
    
    @staticmethod
    def normalize_pair(pair: dict) -> dict:
        base = pair["baseToken"]
        quote = pair["quoteToken"]
        liquidity = pair.get("liquidity") or {}
        volume = pair.get("volume") or {}
    
        return {
            "chain": pair.get("chainId"),
            "dex": pair.get("dexId"),
            "pair_address": pair.get("pairAddress"),
            "token_address": base.get("address"),
            "token_name": base.get("name"),
            "token_symbol": base.get("symbol"),
            "quote_symbol": quote.get("symbol"),
            "price_usd": pair.get("priceUsd"),
            "liquidity_usd": liquidity.get("usd"),
            "volume_24h_usd": volume.get("h24"),
            "market_cap": pair.get("marketCap"),
            "pair_created_at": pair.get("pairCreatedAt"),
            "source_url": pair.get("url"),
            "discovery_status": "requires_risk_assessment",
        }
    
    def discover(self) -> list[dict]:
        profiles = self.get_latest_solana_profiles()
    
        addresses = list(
            dict.fromkeys(
                profile["tokenAddress"] for profile in profiles
            )
        )
    
        pairs = self.get_token_pairs(addresses)
    
        return [
            self.normalize_pair(pair)
            for pair in pairs
            if self.validate_pair(pair)
        ]