from datetime import datetime
import math
from typing import Any


class MarketAnalystError(Exception):
    """Raised when market analysis cannot be completed."""


class MarketAnalystAgent:
    """Analyses validated market data without authorizing trading."""

    @staticmethod
    def _number(value: Any, field: str) -> float:
        if isinstance(value, bool):
            raise MarketAnalystError(f"Invalid market field: {field}")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise MarketAnalystError(f"Invalid or missing market field: {field}")

        if not math.isfinite(number) or number < 0:
            raise MarketAnalystError(f"Invalid market value: {field}")
        return number

    @staticmethod
    def _validate_received_at(value):
        if value is None:
            return
        if not isinstance(value, str):
            raise MarketAnalystError("received_at must be an ISO timestamp.")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise MarketAnalystError("received_at is invalid.") from exc
        if parsed.tzinfo is None:
            raise MarketAnalystError("received_at must include a timezone.")

    def analyze(self, market_data: dict) -> dict:
        if not isinstance(market_data, dict):
            raise MarketAnalystError("Market data must be a dictionary.")

        price = self._number(market_data.get("price_usd"), "price_usd")
        liquidity = self._number(
            market_data.get("liquidity_usd"), "liquidity_usd"
        )
        volume = self._number(
            market_data.get("volume_24h_usd"), "volume_24h_usd"
        )
        self._validate_received_at(market_data.get("received_at"))

        if price <= 0:
            raise MarketAnalystError("Token price must be greater than zero.")

        volume_to_liquidity = volume / liquidity if liquidity > 0 else None

        if liquidity == 0:
            liquidity_assessment = "unavailable"
        elif liquidity < 10000:
            liquidity_assessment = "low"
        elif liquidity < 50000:
            liquidity_assessment = "moderate"
        else:
            liquidity_assessment = "strong"

        if volume == 0:
            activity_assessment = "inactive"
        elif volume_to_liquidity is not None and volume_to_liquidity >= 1:
            activity_assessment = "high"
        else:
            activity_assessment = "normal"

        return {
            "token_address": market_data.get("token_address"),
            "token_symbol": market_data.get("token_symbol"),
            "price_usd": price,
            "liquidity_usd": liquidity,
            "volume_24h_usd": volume,
            "volume_to_liquidity": volume_to_liquidity,
            "liquidity_assessment": liquidity_assessment,
            "activity_assessment": activity_assessment,
            "source": market_data.get("source"),
            "received_at": market_data.get("received_at"),
            "source_observed_at": market_data.get("source_observed_at"),
            "source_timestamp_available": (
                market_data.get("source_timestamp_available") is True
            ),
            "market_status": "analysis_complete",
            "trading_authorized": False,
        }
