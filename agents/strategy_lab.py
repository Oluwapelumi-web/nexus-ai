from dataclasses import dataclass
from math import isfinite
from typing import Any


class StrategyLabError(Exception):
    """Raised when strategy evaluation cannot be completed."""


@dataclass(frozen=True)
class StrategyConfig:
    """Configurable thresholds for the momentum continuation strategy."""

    minimum_liquidity_usd: float = 10_000.0
    minimum_volume_24h_usd: float = 5_000.0
    minimum_volume_to_liquidity: float = 0.05

    minimum_1h_price_change_pct: float = 1.0
    minimum_6h_price_change_pct: float = 0.5
    maximum_24h_price_change_pct: float = 100.0

    minimum_1h_buys: int = 5

    stop_loss_pct: float = 12.0
    take_profit_pct: float = 25.0
    maximum_holding_minutes: int = 240

    def __post_init__(self):
        numeric_fields = (
            "minimum_liquidity_usd",
            "minimum_volume_24h_usd",
            "minimum_volume_to_liquidity",
            "minimum_1h_price_change_pct",
            "minimum_6h_price_change_pct",
            "maximum_24h_price_change_pct",
            "stop_loss_pct",
            "take_profit_pct",
        )

        for field in numeric_fields:
            value = getattr(self, field)

            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                or value < 0
            ):
                raise StrategyLabError(
                    f"Invalid strategy configuration: {field}"
                )

        if self.minimum_liquidity_usd <= 0:
            raise StrategyLabError(
                "Minimum liquidity must be greater than zero."
            )

        if self.minimum_volume_24h_usd <= 0:
            raise StrategyLabError(
                "Minimum volume must be greater than zero."
            )

        if self.stop_loss_pct <= 0:
            raise StrategyLabError(
                "Stop loss must be greater than zero."
            )

        if self.take_profit_pct <= self.stop_loss_pct:
            raise StrategyLabError(
                "Take profit must exceed stop loss."
            )

        if (
            isinstance(self.minimum_1h_buys, bool)
            or not isinstance(self.minimum_1h_buys, int)
            or self.minimum_1h_buys < 0
        ):
            raise StrategyLabError(
                "Minimum 1h buys must be a non-negative integer."
            )

        if (
            isinstance(self.maximum_holding_minutes, bool)
            or not isinstance(self.maximum_holding_minutes, int)
            or self.maximum_holding_minutes <= 0
        ):
            raise StrategyLabError(
                "Maximum holding time must be a positive integer."
            )


class StrategyLab:
    """
    Evaluates Solana token opportunities using market momentum,
    liquidity, volume and transaction activity.

    This engine produces research signals only. It cannot execute
    or authorize trades.
    """

    STRATEGY_ID = "solana_momentum_continuation_v1"

    def __init__(self, config: StrategyConfig | None = None):
        self.config = config or StrategyConfig()

    @staticmethod
    def _number(value: Any, field: str) -> float:
        if isinstance(value, bool):
            raise StrategyLabError(f"Invalid market field: {field}")

        try:
            number = float(value)
        except (TypeError, ValueError):
            raise StrategyLabError(
                f"Invalid or missing market field: {field}"
            )

        if not isfinite(number):
            raise StrategyLabError(
                f"Non-finite market value: {field}"
            )

        return number

    @classmethod
    def _optional_number(
        cls,
        value: Any,
        field: str,
    ) -> float | None:
        if value is None:
            return None

        return cls._number(value, field)

    @staticmethod
    def _optional_count(value: Any, field: str) -> int | None:
        if value is None:
            return None

        if isinstance(value, bool):
            raise StrategyLabError(
                f"Invalid transaction count: {field}"
            )

        try:
            number = float(value)
        except (TypeError, ValueError):
            raise StrategyLabError(
                f"Invalid transaction count: {field}"
            )

        if (
            not isfinite(number)
            or number < 0
            or not number.is_integer()
        ):
            raise StrategyLabError(
                f"Invalid transaction count: {field}"
            )

        return int(number)

    @staticmethod
    def _clamp(value: float, maximum: float) -> float:
        return min(max(value, 0.0), maximum)

    def _score(
        self,
        liquidity: float,
        volume: float,
        price_change_1h: float | None,
        price_change_6h: float | None,
        buys: int | None,
        sells: int | None,
    ) -> float:
        config = self.config

        liquidity_score = (
            min(liquidity / config.minimum_liquidity_usd, 1.0) * 20
        )

        volume_score = (
            min(volume / config.minimum_volume_24h_usd, 1.0) * 15
        )

        momentum_1h_score = (
            self._clamp(price_change_1h or 0.0, 20.0)
            / 20.0
            * 25
        )

        momentum_6h_score = (
            self._clamp(price_change_6h or 0.0, 30.0)
            / 30.0
            * 20
        )

        activity_score = 0.0

        if buys is not None and sells is not None:
            activity_score += (
                min(
                    buys / max(config.minimum_1h_buys * 2, 1),
                    1.0,
                )
                * 10
            )

            if buys > sells:
                activity_score += 10

        return round(
            min(
                liquidity_score
                + volume_score
                + momentum_1h_score
                + momentum_6h_score
                + activity_score,
                100.0,
            ),
            2,
        )

    def evaluate_token(self, token: dict) -> dict:
        if not isinstance(token, dict):
            raise StrategyLabError(
                "Token market data must be a dictionary."
            )

        token_address = token.get("token_address")
        token_symbol = token.get("token_symbol")

        if (
            not isinstance(token_address, str)
            or not token_address.strip()
        ):
            raise StrategyLabError("Token address is missing.")

        if token.get("chain") != "solana":
            raise StrategyLabError(
                "Strategy Lab only evaluates Solana tokens."
            )

        if (
            not isinstance(token_symbol, str)
            or not token_symbol.strip()
        ):
            raise StrategyLabError("Token symbol is missing.")

        price = self._number(token.get("price_usd"), "price_usd")
        liquidity = self._number(
            token.get("liquidity_usd"),
            "liquidity_usd",
        )
        volume = self._number(
            token.get("volume_24h_usd"),
            "volume_24h_usd",
        )

        if price <= 0 or liquidity < 0 or volume < 0:
            raise StrategyLabError(
                "Price must be positive; liquidity and volume cannot be negative."
            )

        change_1h = self._optional_number(
            token.get("price_change_1h_pct"),
            "price_change_1h_pct",
        )
        change_6h = self._optional_number(
            token.get("price_change_6h_pct"),
            "price_change_6h_pct",
        )
        change_24h = self._optional_number(
            token.get("price_change_24h_pct"),
            "price_change_24h_pct",
        )

        buys = self._optional_count(
            token.get("buys_1h"),
            "buys_1h",
        )
        sells = self._optional_count(
            token.get("sells_1h"),
            "sells_1h",
        )

        config = self.config
        volume_to_liquidity = (
            volume / liquidity if liquidity > 0 else None
        )

        reasons = []
        warnings = []
        rejected = False

        if liquidity < config.minimum_liquidity_usd:
            reasons.append("Liquidity is below the strategy minimum.")
            rejected = True

        if volume < config.minimum_volume_24h_usd:
            reasons.append("24-hour volume is below the strategy minimum.")
            rejected = True

        if (
            volume_to_liquidity is None
            or volume_to_liquidity
            < config.minimum_volume_to_liquidity
        ):
            reasons.append(
                "Volume-to-liquidity ratio is below the strategy minimum."
            )
            rejected = True

        if (
            change_24h is not None
            and change_24h > config.maximum_24h_price_change_pct
        ):
            reasons.append(
                "24-hour price increase exceeds the maximum entry threshold."
            )
            rejected = True

        momentum_data_available = all(
            value is not None
            for value in (change_1h, change_6h, buys, sells)
        )

        if not momentum_data_available:
            warnings.append(
                "Insufficient momentum or transaction data; no buy candidate can be produced."
            )

        momentum_passed = False

        if momentum_data_available:
            momentum_passed = (
                change_1h >= config.minimum_1h_price_change_pct
                and change_6h >= config.minimum_6h_price_change_pct
                and buys >= config.minimum_1h_buys
                and buys > sells
            )

            if change_1h < config.minimum_1h_price_change_pct:
                reasons.append("1-hour momentum is below the minimum.")

            if change_6h < config.minimum_6h_price_change_pct:
                reasons.append("6-hour momentum is below the minimum.")

            if buys < config.minimum_1h_buys:
                reasons.append(
                    "1-hour buy count is below the minimum."
                )

            if buys <= sells:
                reasons.append(
                    "Buy activity does not exceed sell activity."
                )

        score = self._score(
            liquidity=liquidity,
            volume=volume,
            price_change_1h=change_1h,
            price_change_6h=change_6h,
            buys=buys,
            sells=sells,
        )

        if rejected:
            signal = "REJECT"
        elif momentum_passed:
            signal = "BUY_CANDIDATE"
            reasons.append(
                "Liquidity, volume, momentum and buy-pressure conditions passed."
            )
        else:
            signal = "WATCH"

        return {
            "strategy_id": self.STRATEGY_ID,
            "token_address": token_address,
            "token_symbol": token_symbol,
            "signal": signal,
            "score": score,
            "reference_price_usd": price,
            "market_metrics": {
                "liquidity_usd": liquidity,
                "volume_24h_usd": volume,
                "volume_to_liquidity": volume_to_liquidity,
                "price_change_1h_pct": change_1h,
                "price_change_6h_pct": change_6h,
                "price_change_24h_pct": change_24h,
                "buys_1h": buys,
                "sells_1h": sells,
            },
            "reasons": reasons,
            "warnings": warnings,
            "entry_conditions": {
                "conditions_passed": signal == "BUY_CANDIDATE",
                "requires_fresh_market_data": True,
                "requires_independent_risk_approval": True,
                "reference_price_is_not_an_execution_quote": True,
            },
            "exit_plan": {
                "stop_loss_pct": config.stop_loss_pct,
                "take_profit_pct": config.take_profit_pct,
                "maximum_holding_minutes": (
                    config.maximum_holding_minutes
                ),
                "execution_status": "not_executed",
            },
            "trading_authorized": False,
        }

    def evaluate_universe(self, tokens: list[dict]) -> list[dict]:
        if not isinstance(tokens, list):
            raise StrategyLabError(
                "Token universe must be a list."
            )

        results = [
            self.evaluate_token(token)
            for token in tokens
        ]

        priority = {
            "BUY_CANDIDATE": 0,
            "WATCH": 1,
            "REJECT": 2,
        }

        return sorted(
            results,
            key=lambda result: (
                priority[result["signal"]],
                -result["score"],
            ),
        )
