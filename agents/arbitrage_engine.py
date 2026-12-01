from datetime import datetime, timezone
from math import isfinite
from typing import Any

class ArbitrageEngineError(Exception):
    """Raised when arbitrage analysis cannot be completed."""

class ArbitrageEngine:
    """Evaluates theoretical price differences between markets."""
    
    def __init__(self, max_data_age_seconds: float = 30.0):
        if (
            isinstance(max_data_age_seconds, bool)
            or not isinstance(max_data_age_seconds, (int, float))
            or not isfinite(max_data_age_seconds)
            or max_data_age_seconds <= 0
        ):
            raise ArbitrageEngineError(
                "Maximum data age must be a positive finite number."
            )
    
        self.max_data_age_seconds = float(max_data_age_seconds)
    
    @staticmethod
    def _number(value: Any, field: str) -> float:
        if isinstance(value, bool):
            raise ArbitrageEngineError(
                f"Invalid market value: {field}"
            )
    
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ArbitrageEngineError(
                f"Invalid or missing market field: {field}"
            )
    
        if not isfinite(number) or number < 0:
            raise ArbitrageEngineError(
                f"Invalid market value: {field}"
            )
    
        return number
    
    @staticmethod
    def _validate_market(market: dict, label: str) -> dict:
        if not isinstance(market, dict):
            raise ArbitrageEngineError(
                f"{label} market must be a dictionary."
            )
    
        required_fields = (
            "token_address",
            "quote_address",
            "pair_address",
            "price_usd",
            "liquidity_usd",
            "observed_at",
        )
    
        for field in required_fields:
            if market.get(field) is None:
                raise ArbitrageEngineError(
                    f"{label} market is missing: {field}"
                )
    
        for field in (
            "token_address",
            "quote_address",
            "pair_address",
        ):
            if (
                not isinstance(market[field], str)
                or not market[field].strip()
            ):
                raise ArbitrageEngineError(
                    f"Invalid {label} market field: {field}"
                )
    
        price = ArbitrageEngine._number(
            market["price_usd"], f"{label}.price_usd"
        )
        liquidity = ArbitrageEngine._number(
            market["liquidity_usd"], f"{label}.liquidity_usd"
        )
    
        if price <= 0:
            raise ArbitrageEngineError(
                f"{label} market price must be greater than zero."
            )
    
        if liquidity <= 0:
            raise ArbitrageEngineError(
                f"{label} market liquidity must be greater than zero."
            )
    
        timestamp = market["observed_at"]
    
        if not isinstance(timestamp, datetime):
            raise ArbitrageEngineError(
                f"{label} market timestamp must be a datetime."
            )
    
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ArbitrageEngineError(
                f"{label} market timestamp must include a timezone."
            )
    
        return {
            **market,
            "price_usd": price,
            "liquidity_usd": liquidity,
            "observed_at": timestamp.astimezone(timezone.utc),
        }
    
    def analyze(
        self,
        market_a: dict,
        market_b: dict,
        notional_usd: float,
        buy_fee_rate: float,
        sell_fee_rate: float,
        buy_slippage_rate: float,
        sell_slippage_rate: float,
        network_cost_usd: float,
        minimum_liquidity_usd: float = 0.0,
    ) -> dict:
        """Calculate a theoretical arbitrage opportunity.
    
        Fee and slippage rates are decimal fractions:
        0.01 means 1%.
    
        Network cost is supplied in USD. No universal fee is assumed.
        """
    
        now = datetime.now(timezone.utc)
    
        buy = self._validate_market(market_a, "First")
        sell = self._validate_market(market_b, "Second")
    
        for market in (buy, sell):
            age = (now - market["observed_at"]).total_seconds()
    
            if age < 0 or age > self.max_data_age_seconds:
                raise ArbitrageEngineError(
                    "Market observation is stale or from the future."
                )
    
        if buy["token_address"] != sell["token_address"]:
            raise ArbitrageEngineError(
    "Markets must contain the same token."
            )
    
        if buy["quote_address"] != sell["quote_address"]:
            raise ArbitrageEngineError(
                "Markets must use the same quote token."
            )
    
        if buy["pair_address"] == sell["pair_address"]:
            raise ArbitrageEngineError(
                "Markets must represent different pools."
            )
    
        notional = self._number(notional_usd, "notional_usd")
        buy_fee = self._number(buy_fee_rate, "buy_fee_rate")
        sell_fee = self._number(sell_fee_rate, "sell_fee_rate")
        buy_slippage = self._number(
            buy_slippage_rate, "buy_slippage_rate"
        )
        sell_slippage = self._number(
            sell_slippage_rate, "sell_slippage_rate"
        )
        network_cost = self._number(
            network_cost_usd, "network_cost_usd"
        )
        minimum_liquidity = self._number(
            minimum_liquidity_usd, "minimum_liquidity_usd"
        )
    
        if notional <= 0:
            raise ArbitrageEngineError(
                "Notional amount must be greater than zero."
            )
    
        for field, rate in (
            ("buy_fee_rate", buy_fee),
            ("sell_fee_rate", sell_fee),
            ("buy_slippage_rate", buy_slippage),
            ("sell_slippage_rate", sell_slippage),
        ):
            if rate >= 1:
                raise ArbitrageEngineError(
                    f"{field} must be less than 1."
                )
    
        if (
            buy_fee + buy_slippage >= 1
            or sell_fee + sell_slippage >= 1
        ):
            raise ArbitrageEngineError(
                "Combined fee and slippage rates must be less than 1."
            )

        if (
            buy["liquidity_usd"] < minimum_liquidity
            or sell["liquidity_usd"] < minimum_liquidity
        ):
            raise ArbitrageEngineError(
                "Market liquidity is below the required minimum."
            )

        buy_price = buy["price_usd"]
        sell_price = sell["price_usd"]

        if sell_price <= buy_price:
            raise ArbitrageEngineError(
                "No positive price spread exists."
            )

        gross_spread = sell_price - buy_price
        gross_spread_percentage = (
            gross_spread / buy_price
        ) * 100

        gross_sell_proceeds = (
            notional * (sell_price / buy_price)
        )

        buy_costs = notional * (
            buy_fee + buy_slippage
        )

        sell_costs = gross_sell_proceeds * (
            sell_fee + sell_slippage
        )

        estimated_costs = (
            buy_costs + sell_costs + network_cost
        )

        estimated_gross_profit = (
            gross_sell_proceeds - notional
        )

        estimated_net_profit = (
            estimated_gross_profit - estimated_costs
        )

        estimated_buy_cost = notional + buy_costs

        estimated_sell_proceeds = (
            gross_sell_proceeds - sell_costs
        )
        return {
                "token_address": buy["token_address"],
                "buy_pair": buy["pair_address"],
                "sell_pair": sell["pair_address"],
                "buy_price_usd": buy_price,
                "sell_price_usd": sell_price,
                "gross_spread_usd": gross_spread,
                "gross_spread_percentage": gross_spread_percentage,
                "notional_usd": notional,
                "estimated_costs_usd": estimated_costs,
                "estimated_net_profit_usd": estimated_net_profit,
                "opportunity_status": (
                    "positive_estimate"
                    if estimated_net_profit > 0
                    else "unprofitable_estimate"
                ),
                "trading_authorized": False,
                "requires_risk_assessment": True,
            }