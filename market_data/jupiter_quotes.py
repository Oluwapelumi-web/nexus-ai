"""Read-only Jupiter Swap API v2 quotes for paper-trading calculations.

This module never supplies a taker, signs a transaction, or calls /execute.
"""

from __future__ import annotations

import math
import threading
import time
from datetime import datetime, timezone

import httpx


JUPITER_ORDER_URL = "https://api.jup.ag/swap/v2/order"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
WSOL_MINT = "So11111111111111111111111111111111111111112"
USDC_DECIMALS = 6
WSOL_DECIMALS = 9
_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


class JupiterQuoteError(ValueError):
    """A provider response is unavailable, malformed, stale, or unsafe."""


def _valid_public_key(value: str) -> bool:
    if not isinstance(value, str) or not value or any(char not in _BASE58 for char in value):
        return False
    number = 0
    for char in value:
        number = number * 58 + _BASE58.index(char)
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    raw = b"\0" * (len(value) - len(value.lstrip("1"))) + raw
    return len(raw) == 32


def _finite_number(value, field: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool):
        raise JupiterQuoteError(f"Jupiter {field} is invalid.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise JupiterQuoteError(f"Jupiter {field} is missing or invalid.") from exc
    if not math.isfinite(number) or number < minimum:
        raise JupiterQuoteError(f"Jupiter {field} is outside the accepted range.")
    return number


def _integer(value, field: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool):
        raise JupiterQuoteError(f"Jupiter {field} is invalid.")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.isdecimal():
        number = int(value)
    else:
        raise JupiterQuoteError(f"Jupiter {field} is missing or invalid.")
    if number < minimum:
        raise JupiterQuoteError(f"Jupiter {field} is outside the accepted range.")
    return number


class JupiterSwapQuoteClient:
    """Request and validate exact-in, quote-only Jupiter orders."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        timeout: float = 8.0,
        slippage_bps: int = 100,
        minimum_request_interval_seconds: float | None = None,
        http_get=None,
        clock=time.monotonic,
        sleep=time.sleep,
    ):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("Jupiter timeout must be positive.")
        if isinstance(slippage_bps, bool) or not isinstance(slippage_bps, int) or not 0 <= slippage_bps <= 10000:
            raise ValueError("Jupiter slippage must be between 0 and 10000 basis points.")
        self.api_key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        self.timeout = float(timeout)
        self.slippage_bps = slippage_bps
        self.minimum_request_interval_seconds = (
            0.0 if self.api_key else 2.0
        ) if minimum_request_interval_seconds is None else float(minimum_request_interval_seconds)
        if self.minimum_request_interval_seconds < 0:
            raise ValueError("Jupiter request interval cannot be negative.")
        self._http_get = http_get or httpx.get
        self._clock = clock
        self._sleep = sleep
        self._rate_lock = threading.Lock()
        self._last_request_at = None

    def _wait_rate_limit(self):
        with self._rate_lock:
            now = self._clock()
            if self._last_request_at is not None:
                remaining = self.minimum_request_interval_seconds - (now - self._last_request_at)
                if remaining > 0:
                    self._sleep(remaining)
            self._last_request_at = self._clock()

    @staticmethod
    def _validate_route(
        route_plan: list, input_mint: str, output_mint: str,
        input_amount: int, output_amount: int, fee_bps: int = 0,
    ) -> int:
        if not isinstance(route_plan, list) or not route_plan:
            raise JupiterQuoteError("Jupiter returned no executable route plan.")
        edges = []
        for item in route_plan:
            info = item.get("swapInfo") if isinstance(item, dict) else None
            if not isinstance(info, dict):
                raise JupiterQuoteError("Jupiter route plan is malformed.")
            source = info.get("inputMint")
            destination = info.get("outputMint")
            if not _valid_public_key(source) or not _valid_public_key(destination):
                raise JupiterQuoteError("Jupiter route contains an invalid mint.")
            edge_input = _integer(info.get("inAmount"), "route input amount", minimum=1)
            edge_output = _integer(info.get("outAmount"), "route output amount", minimum=1)
            edges.append((source, destination, edge_input, edge_output))

        reachable = {input_mint}
        while True:
            expanded = reachable | {end for start, end, _, _ in edges if start in reachable}
            if expanded == reachable:
                break
            reachable = expanded
        first_hops = [edge for edge in edges if edge[0] == input_mint]
        final_hops = [edge for edge in edges if edge[1] == output_mint]
        if output_mint not in reachable or not first_hops or not final_hops:
            raise JupiterQuoteError("Jupiter route does not connect the requested mints.")
        if sum(edge[2] for edge in first_hops) != input_amount:
            raise JupiterQuoteError("Jupiter route input amounts do not sum to the requested amount.")
        route_output_amount = sum(edge[3] for edge in final_hops)
        if output_amount > route_output_amount:
            raise JupiterQuoteError("Jupiter quote output exceeds the connected route output.")
        fee_adjustment = route_output_amount - output_amount
        if fee_adjustment:
            # Swap API v2 reports route-plan output before its platform-fee
            # adjustment, while top-level outAmount is the net quote amount.
            # Accept only the declared fee (with one unit for integer rounding).
            expected_fee = route_output_amount * fee_bps // 10_000
            if fee_bps <= 0 or fee_adjustment not in {expected_fee, expected_fee + 1}:
                raise JupiterQuoteError("Jupiter route output does not reconcile with its declared quote fee.")
        return route_output_amount

    def quote_exact_in(self, input_mint: str, output_mint: str, amount: int) -> dict:
        if not self.api_key:
            raise JupiterQuoteError("Jupiter API key is not configured.")
        if not _valid_public_key(input_mint) or not _valid_public_key(output_mint) or input_mint == output_mint:
            raise JupiterQuoteError("Jupiter quote mints are invalid or identical.")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise JupiterQuoteError("Jupiter input amount must be a positive integer.")

        params = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": str(amount),
            "slippageBps": self.slippage_bps,
        }
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        self._wait_rate_limit()
        try:
            response = self._http_get(
                JUPITER_ORDER_URL, params=params, headers=headers, timeout=self.timeout,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise JupiterQuoteError(f"Jupiter quote request failed ({type(exc).__name__}).") from exc

        if not isinstance(payload, dict):
            raise JupiterQuoteError("Jupiter quote response is not an object.")
        if payload.get("error") or payload.get("errorCode") is not None:
            raise JupiterQuoteError("Jupiter did not return a usable route.")
        if payload.get("inputMint") != input_mint or payload.get("outputMint") != output_mint:
            raise JupiterQuoteError("Jupiter quote mint identity does not match the request.")
        if _integer(payload.get("inAmount"), "input amount", minimum=1) != amount:
            raise JupiterQuoteError("Jupiter quote input amount does not match the request.")
        output_amount = _integer(payload.get("outAmount"), "output amount", minimum=1)
        fee_bps = _integer(payload.get("feeBps"), "fee", minimum=0)
        if fee_bps > 10000:
            raise JupiterQuoteError("Jupiter fee or slippage exceeds 100 percent.")
        if "transaction" not in payload or payload.get("transaction") is not None:
            raise JupiterQuoteError("Jupiter response was not quote-only; transaction data is rejected.")
        if payload.get("taker") not in (None, ""):
            raise JupiterQuoteError("Jupiter unexpectedly associated a taker with a quote-only request.")
        route_plan = payload.get("routePlan")
        route_output_amount = self._validate_route(
            route_plan, input_mint, output_mint, amount, output_amount, fee_bps,
        )
        if route_output_amount != output_amount:
            platform_fee = payload.get("platformFee")
            if not isinstance(platform_fee, dict):
                raise JupiterQuoteError("Jupiter platform fee metadata is missing.")
            platform_fee_bps = _integer(
                platform_fee.get("feeBps"), "platform fee", minimum=0,
            )
            if platform_fee_bps != fee_bps:
                raise JupiterQuoteError("Jupiter platform fee metadata does not match the declared fee.")

        in_usd = _finite_number(payload.get("inUsdValue"), "input USD value", minimum=0.0000001)
        out_usd = _finite_number(payload.get("outUsdValue"), "output USD value", minimum=0.0000001)
        price_impact = _finite_number(
            payload.get("priceImpact"), "price impact", minimum=-100.0,
        )
        slippage_bps = _integer(payload.get("slippageBps"), "slippage", minimum=0)
        signature_fee = _integer(payload.get("signatureFeeLamports"), "signature fee", minimum=0)
        priority_fee = _integer(payload.get("prioritizationFeeLamports"), "priority fee", minimum=0)
        rent_fee = _integer(payload.get("rentFeeLamports"), "rent fee", minimum=0)
        if slippage_bps > 10000:
            raise JupiterQuoteError("Jupiter fee or slippage exceeds 100 percent.")

        retrieved_at = datetime.now(timezone.utc)
        expiry = payload.get("expireAt")
        if expiry is not None:
            if not isinstance(expiry, str):
                raise JupiterQuoteError("Jupiter expiry timestamp is malformed.")
            try:
                parsed_expiry = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
            except ValueError as exc:
                raise JupiterQuoteError("Jupiter expiry timestamp is malformed.") from exc
            if parsed_expiry.tzinfo is None or parsed_expiry <= retrieved_at:
                raise JupiterQuoteError("Jupiter quote has expired or has no timezone.")

        return {
            "provider": "Jupiter Swap API v2",
            "provider_endpoint": JUPITER_ORDER_URL,
            "retrieved_at": retrieved_at.isoformat(),
            "input_mint": input_mint,
            "output_mint": output_mint,
            "input_amount": amount,
            "output_amount": output_amount,
            "route_output_amount_before_quote_fee": route_output_amount,
            "output_amount_fee_adjustment": route_output_amount - output_amount,
            "input_usd_value": in_usd,
            "output_usd_value": out_usd,
            "price_impact_pct": price_impact,
            "slippage_bps": slippage_bps,
            "fee_bps": fee_bps,
            "signature_fee_lamports": signature_fee,
            "priority_fee_lamports": priority_fee,
            "rent_fee_lamports": rent_fee,
            "gasless": payload.get("gasless") if isinstance(payload.get("gasless"), bool) else None,
            "router": payload.get("router") if isinstance(payload.get("router"), str) else None,
            "quote_id": payload.get("quoteId") if isinstance(payload.get("quoteId"), str) else None,
            "route": [
                {
                    "label": item["swapInfo"].get("label"),
                    "input_mint": item["swapInfo"]["inputMint"],
                    "output_mint": item["swapInfo"]["outputMint"],
                    "input_amount": int(item["swapInfo"]["inAmount"]),
                    "output_amount": int(item["swapInfo"]["outAmount"]),
                }
                for item in route_plan
            ],
        }


class JupiterPaperQuoteProvider:
    """Adapt validated Jupiter quotes to RiskCommand and paper-executor schemas."""

    def __init__(
        self,
        client: JupiterSwapQuoteClient,
        *,
        max_quote_age_seconds: float = 15.0,
        max_price_impact_pct: float = 1.0,
        max_slippage_pct: float = 3.0,
        sol_price_cache_seconds: float = 10.0,
    ):
        self.client = client
        self.max_quote_age_seconds = max_quote_age_seconds
        self.max_price_impact_pct = max_price_impact_pct
        self.max_slippage_pct = max_slippage_pct
        self.sol_price_cache_seconds = sol_price_cache_seconds
        self._sol_price_lock = threading.Lock()
        self._sol_price_cached = None

    @staticmethod
    def _verified_decimals(token: dict) -> int:
        decimals = token.get("verified_token_decimals")
        if token.get("verified_mint_address") != token.get("token_address"):
            raise JupiterQuoteError("Matching Solana mint metadata is unavailable.")
        if isinstance(decimals, bool) or not isinstance(decimals, int) or not 0 <= decimals <= 18:
            raise JupiterQuoteError("Verified Solana token decimals are unavailable.")
        return decimals

    def _check_quote_limits(self, quote: dict) -> None:
        if abs(quote["price_impact_pct"]) > self.max_price_impact_pct:
            raise JupiterQuoteError("Jupiter quote exceeds the configured price-impact limit.")
        if quote["slippage_bps"] / 100 > self.max_slippage_pct:
            raise JupiterQuoteError("Jupiter quote exceeds the configured slippage limit.")
        retrieved = datetime.fromisoformat(quote["retrieved_at"])
        age = (datetime.now(timezone.utc) - retrieved).total_seconds()
        if age < 0 or age > self.max_quote_age_seconds:
            raise JupiterQuoteError("Jupiter quote is stale.")
        if quote["rent_fee_lamports"] > 0:
            raise JupiterQuoteError("Jupiter rent requirement cannot be represented in this paper ledger.")

    def _network_fee_usd(self, quote: dict) -> float:
        lamports = quote["signature_fee_lamports"] + quote["priority_fee_lamports"]
        if lamports == 0:
            return 0.0
        now = time.monotonic()
        with self._sol_price_lock:
            cached = self._sol_price_cached
            if cached and now - cached[0] <= self.sol_price_cache_seconds:
                sol_usd = cached[1]
            else:
                sol_quote = self.client.quote_exact_in(WSOL_MINT, USDC_MINT, 10 ** WSOL_DECIMALS)
                sol_usd = sol_quote["input_usd_value"]
                if not math.isfinite(sol_usd) or sol_usd <= 0:
                    raise JupiterQuoteError("Jupiter did not provide a valid SOL USD value for fee conversion.")
                self._sol_price_cached = (now, sol_usd)
        return lamports * sol_usd / 1_000_000_000

    @staticmethod
    def _price(quote: dict, output_decimals: int) -> float:
        tokens_out = quote["output_amount"] / (10 ** output_decimals)
        price = quote["output_usd_value"] / tokens_out
        if not math.isfinite(price) or price <= 0:
            raise JupiterQuoteError("Jupiter quote did not yield a valid token price.")
        return price

    @staticmethod
    def _sell_price(quote: dict, input_decimals: int) -> float:
        tokens_in = quote["input_amount"] / (10 ** input_decimals)
        price = quote["output_usd_value"] / tokens_in
        if not math.isfinite(price) or price <= 0:
            raise JupiterQuoteError("Jupiter sell quote did not yield a valid token price.")
        return price

    def market_snapshot(self, token: dict, signal: dict) -> dict:
        decimals = self._verified_decimals(token)
        quote = self.client.quote_exact_in(USDC_MINT, token["token_address"], 1_000_000)
        self._check_quote_limits(quote)
        return {
            "chain": "solana", "token_address": token["token_address"],
            "observed_at": quote["retrieved_at"], "price_usd": self._price(quote, decimals),
            "liquidity_usd": token.get("liquidity_usd"),
            "pool_address": token.get("pair_address"),
            "pool_identity_status": "dexscreener_indexed_claim_unverified",
            "liquidity_source": token.get("source"),
            "liquidity_retrieved_at": token.get("received_at"),
            "liquidity_source_observed_at": token.get("source_observed_at"),
            "market_observation_type": "Jupiter quote retrieval; no on-chain observation slot provided",
            "slippage_pct": quote["slippage_bps"] / 100,
            "price_impact_pct": quote["price_impact_pct"],
            "source": quote["provider"], "quote_id": quote["quote_id"],
            "quote_route": quote["route"], "quote_fee_bps": quote["fee_bps"],
            "retrieved_at": quote["retrieved_at"],
            "quote_execution_guaranteed": False,
        }

    def execution_quote(self, token: dict, signal: dict, approval: dict) -> dict:
        decimals = self._verified_decimals(token)
        position = approval.get("position") if isinstance(approval, dict) else None
        notional = position.get("notional_usd") if isinstance(position, dict) else None
        if isinstance(notional, bool) or not isinstance(notional, (int, float)) or not math.isfinite(notional) or notional <= 0:
            raise JupiterQuoteError("Risk-approved paper notional is invalid.")
        input_amount = int(math.floor(float(notional) * 10 ** USDC_DECIMALS))
        if input_amount <= 0:
            raise JupiterQuoteError("Risk-approved notional is below the provider quote precision.")
        quote = self.client.quote_exact_in(USDC_MINT, token["token_address"], input_amount)
        self._check_quote_limits(quote)
        expected_usd = input_amount / (10 ** USDC_DECIMALS)
        if abs(quote["input_usd_value"] - expected_usd) > max(0.05, expected_usd * 0.01):
            raise JupiterQuoteError("Jupiter quote USD value differs materially from the approved notional.")
        return {
            "chain": "solana", "token_address": token["token_address"],
            "observed_at": quote["retrieved_at"], "price_usd": self._price(quote, decimals),
            "slippage_pct": quote["slippage_bps"] / 100,
            "price_impact_pct": quote["price_impact_pct"],
            "fee_pct": quote["fee_bps"] / 100,
            "network_fee_usd": self._network_fee_usd(quote),
            "token_decimals": decimals, "source": quote["provider"],
            "quote_id": quote["quote_id"], "quote_route": quote["route"],
            "input_amount": quote["input_amount"], "output_amount": quote["output_amount"],
            "input_usd_value": quote["input_usd_value"], "output_usd_value": quote["output_usd_value"],
            "retrieved_at": quote["retrieved_at"],
            "quote_execution_guaranteed": False,
        }

    def portfolio_quote(self, position: dict) -> dict:
        token_address = position.get("token_address")
        decimals = position.get("token_decimals")
        quantity = position.get("quantity")
        if not _valid_public_key(token_address):
            raise JupiterQuoteError("Position token address is invalid.")
        if isinstance(decimals, bool) or not isinstance(decimals, int) or not 0 <= decimals <= 18:
            raise JupiterQuoteError("Position token decimals are unavailable.")
        if isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or not math.isfinite(quantity) or quantity <= 0:
            raise JupiterQuoteError("Position quantity is invalid.")
        amount = int(math.floor(quantity * 10 ** decimals))
        quote = self.client.quote_exact_in(token_address, USDC_MINT, amount)
        self._check_quote_limits(quote)
        return {
            "chain": "solana", "token_address": token_address,
            "observed_at": quote["retrieved_at"], "price_usd": self._sell_price(quote, decimals),
            "slippage_pct": quote["slippage_bps"] / 100,
            "fee_pct": quote["fee_bps"] / 100,
            "network_fee_usd": self._network_fee_usd(quote),
            "token_decimals": decimals, "source": quote["provider"],
            "quote_id": quote["quote_id"], "retrieved_at": quote["retrieved_at"],
        }
