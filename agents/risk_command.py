from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Any


class RiskCommandError(Exception):
    """Raised when risk evaluation receives invalid input."""


@dataclass(frozen=True)
class RiskConfig:
    """Risk limits for the NEXUS paper-trading system."""

    max_risk_per_trade_pct: float = 1.0
    max_position_pct: float = 10.0
    max_total_exposure_pct: float = 30.0
    max_daily_loss_pct: float = 5.0

    max_pool_liquidity_fraction: float = 0.01
    max_slippage_pct: float = 3.0
    max_price_impact_pct: float = 1.0
    max_entry_price_drift_pct: float = 2.0

    minimum_strategy_score: float = 50.0
    max_signal_age_seconds: float = 60.0
    max_market_data_age_seconds: float = 15.0
    max_safety_data_age_seconds: float = 300.0

    def __post_init__(self):
        percentage_limits = (
            "max_risk_per_trade_pct",
            "max_position_pct",
            "max_total_exposure_pct",
            "max_daily_loss_pct",
            "max_slippage_pct",
            "max_price_impact_pct",
            "max_entry_price_drift_pct",
            "minimum_strategy_score",
        )

        for field in percentage_limits:
            value = getattr(self, field)

            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                or value < 0
            ):
                raise RiskCommandError(
                    f"Invalid risk configuration: {field}"
                )

        if self.max_risk_per_trade_pct <= 0:
            raise RiskCommandError(
                "Maximum risk per trade must be positive."
            )

        if self.max_position_pct <= 0 or self.max_position_pct > 100:
            raise RiskCommandError(
                "Maximum position percentage must be between 0 and 100."
            )

        if (
            self.max_total_exposure_pct <= 0
            or self.max_total_exposure_pct > 100
        ):
            raise RiskCommandError(
                "Maximum exposure percentage must be between 0 and 100."
            )

        if self.max_daily_loss_pct <= 0 or self.max_daily_loss_pct > 100:
            raise RiskCommandError(
                "Maximum daily loss percentage must be between 0 and 100."
            )

        if (
            self.max_pool_liquidity_fraction <= 0
            or self.max_pool_liquidity_fraction > 1
        ):
            raise RiskCommandError(
                "Pool liquidity fraction must be greater than 0 and at most 1."
            )

        if self.minimum_strategy_score > 100:
            raise RiskCommandError(
                "Minimum strategy score cannot exceed 100."
            )

        age_limits = (
            "max_signal_age_seconds",
            "max_market_data_age_seconds",
            "max_safety_data_age_seconds",
        )

        for field in age_limits:
            value = getattr(self, field)

            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                or value <= 0
            ):
                raise RiskCommandError(
                    f"Invalid risk configuration: {field}"
                )


class RiskCommand:
    """
    Independent deterministic risk gate.

    It evaluates a Strategy Lab signal against portfolio state,
    current market data and explicit token-safety evidence.

    Approval is not execution authorization.
    """

    REQUIRED_SAFETY_CHECKS = (
        "mint_authority_revoked",
        "freeze_authority_revoked",
        "lp_locked_or_burned",
        "honeypot_check_passed",
    )

    def __init__(self, config: RiskConfig | None = None):
        self.config = config or RiskConfig()

    @staticmethod
    def _number(value: Any, field: str) -> float:
        if isinstance(value, bool):
            raise RiskCommandError(f"Invalid numeric field: {field}")

        try:
            number = float(value)
        except (TypeError, ValueError):
            raise RiskCommandError(
                f"Invalid or missing numeric field: {field}"
            )

        if not isfinite(number):
            raise RiskCommandError(
                f"Non-finite numeric field: {field}"
            )

        return number

    @staticmethod
    def _timestamp(value: Any, field: str) -> datetime:
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                )
            except ValueError as exc:
                raise RiskCommandError(
                    f"Invalid timestamp: {field}"
                ) from exc

        if not isinstance(value, datetime):
            raise RiskCommandError(
                f"Missing or invalid timestamp: {field}"
            )

        if value.tzinfo is None or value.utcoffset() is None:
            raise RiskCommandError(
                f"Timestamp must include a timezone: {field}"
            )

        return value.astimezone(timezone.utc)

    @staticmethod
    def _require_dict(value: Any, field: str) -> dict:
        if not isinstance(value, dict):
            raise RiskCommandError(
                f"{field} must be a dictionary."
            )
        return value

    def _age_check(
        self,
        timestamp: datetime,
        now: datetime,
        maximum_age: float,
        field: str,
    ) -> str | None:
        age = (now - timestamp).total_seconds()

        if age < 0:
            return f"{field}_from_future"

        if age > maximum_age:
            return f"{field}_stale"

        return None

    def _reject(self, reasons: list[str], **details) -> dict:
        return {
            "decision": "REJECT",
            "approved": False,
            "execution_authorized": False,
            "reasons": reasons,
            "position": None,
            **details,
        }

    def evaluate(
        self,
        signal: dict,
        portfolio: dict,
        token_safety: dict,
        market_snapshot: dict,
        signal_created_at: datetime | str,
        now: datetime | None = None,
    ) -> dict:
        signal = self._require_dict(signal, "Signal")
        portfolio = self._require_dict(portfolio, "Portfolio")
        token_safety = self._require_dict(
            token_safety, "Token safety evidence"
        )
        market = self._require_dict(
            market_snapshot, "Market snapshot"
        )

        now = now or datetime.now(timezone.utc)
        now = self._timestamp(now, "now")

        reasons = []

        # 1. Strategy signal qualification.
        if signal.get("signal") != "BUY_CANDIDATE":
            return self._reject(
                ["strategy_signal_not_eligible"],
                strategy_signal=signal.get("signal"),
            )

        token_address = signal.get("token_address")

        if (
            not isinstance(token_address, str)
            or not token_address.strip()
        ):
            raise RiskCommandError(
                "Strategy signal has no valid token address."
            )

        if signal.get("chain") not in (None, "solana"):
            return self._reject(["unsupported_chain"])

        if market.get("chain") != "solana":
            return self._reject(["market_chain_not_solana"])

        if market.get("token_address") != token_address:
            return self._reject(["market_token_address_mismatch"])

        safety_address = token_safety.get("token_address")

        if safety_address != token_address:
            return self._reject(["safety_token_address_mismatch"])

        score = self._number(
            signal.get("score"),
            "strategy_score",
        )

        if not 0 <= score <= 100:
            raise RiskCommandError(
                "Strategy score must be between 0 and 100."
            )

        if score < self.config.minimum_strategy_score:
            return self._reject(["strategy_score_below_minimum"])

        # 2. Signal and market freshness.
        signal_time = self._timestamp(
            signal_created_at,
            "signal_created_at",
        )

        market_time = self._timestamp(
            market.get("observed_at"),
            "market.observed_at",
        )

        freshness_failures = [
            self._age_check(
                signal_time,
                now,
                self.config.max_signal_age_seconds,
                "signal",
            ),
            self._age_check(
                market_time,
                now,
                self.config.max_market_data_age_seconds,
                "market_data",
            ),
        ]

        reasons.extend(
            reason for reason in freshness_failures if reason
        )

        # 3. Explicit token-safety evidence.
        safety_time = self._timestamp(
            token_safety.get("checked_at"),
            "token_safety.checked_at",
        )

        safety_age_failure = self._age_check(
            safety_time,
            now,
            self.config.max_safety_data_age_seconds,
            "token_safety",
        )

        if safety_age_failure:
            reasons.append(safety_age_failure)

        # The inspector's overall verdict is authoritative.
        # Individual booleans alone must never override UNKNOWN or FAIL.
        if token_safety.get("status") != "PASS":
            reasons.append("token_safety_status_not_pass")

        if token_safety.get("execution_safety_verified") is not True:
            reasons.append("token_safety_not_verified")

        # The inspector's overall decision is mandatory.
        if token_safety.get("status") != "PASS":
            reasons.append("token_safety_status_not_pass")

        if token_safety.get("execution_safety_verified") is not True:
            reasons.append("token_execution_safety_not_verified")

        # Require detailed evidence for every mandatory safety check.
        safety_checks = token_safety.get("checks")

        if not isinstance(safety_checks, dict):
            reasons.append("token_safety_checks_missing")
        else:
            for check in self.REQUIRED_SAFETY_CHECKS:
                evidence = safety_checks.get(check)

                if (
                    not isinstance(evidence, dict)
                    or evidence.get("value") is not True
                    or evidence.get("status") != "PASS"
                ):
                    reasons.append(
                        f"token_safety_check_unverified:{check}"
                    )

            # Token-2022 extensions are an additional mandatory check.
            extension_evidence = safety_checks.get(
                "token2022_extensions"
            )

            if (
                not isinstance(extension_evidence, dict)
                or extension_evidence.get("value") is not True
                or extension_evidence.get("status") != "PASS"
            ):
                reasons.append(
                    "token2022_extensions_not_verified"
                )

        # Keep checking the top-level fields too. Detailed evidence
        # must never override a failed or missing mandatory result.
        for check in self.REQUIRED_SAFETY_CHECKS:
            if token_safety.get(check) is not True:
                reasons.append(f"token_safety_failed:{check}")

        # Require the structured evidence for every safety check.
        structured_checks = token_safety.get("checks")
        if not isinstance(structured_checks, dict):
            reasons.append("token_safety_structured_checks_missing")
            structured_checks = {}

        required_structured_checks = (
            *self.REQUIRED_SAFETY_CHECKS,
            "token2022_extensions",
        )

        for check in required_structured_checks:
            evidence = structured_checks.get(check)

            if not isinstance(evidence, dict):
                reasons.append(f"token_safety_check_missing:{check}")
                continue

            if evidence.get("status") != "PASS":
                reasons.append(f"token_safety_check_not_pass:{check}")

            if evidence.get("value") is not True:
                reasons.append(f"token_safety_check_not_true:{check}")

        # 4. Market conditions.
        entry_price = self._number(
            market.get("price_usd"),
            "market.price_usd",
        )
        liquidity = self._number(
            market.get("liquidity_usd"),
            "market.liquidity_usd",
        )
        slippage = self._number(
            market.get("slippage_pct"),
            "market.slippage_pct",
        )
        price_impact = self._number(
            market.get("price_impact_pct"),
            "market.price_impact_pct",
        )

        reference_price = self._number(
            signal.get("reference_price_usd"),
            "signal.reference_price_usd",
        )

        if entry_price <= 0 or reference_price <= 0:
            raise RiskCommandError(
                "Entry and reference prices must be positive."
            )

        if liquidity <= 0:
            reasons.append("market_liquidity_unavailable")

        if slippage < 0:
            raise RiskCommandError(
                "Slippage cannot be negative."
            )

        if slippage > self.config.max_slippage_pct:
            reasons.append("slippage_above_limit")

        if abs(price_impact) > self.config.max_price_impact_pct:
            reasons.append("price_impact_above_limit")

        price_drift_pct = (
            abs(entry_price - reference_price)
            / reference_price
            * 100
        )

        if (
            price_drift_pct
            > self.config.max_entry_price_drift_pct
        ):
            reasons.append("entry_price_drift_above_limit")

        # 5. Portfolio limits.
        equity = self._number(
            portfolio.get("equity_usd"),
            "portfolio.equity_usd",
        )
        available_balance = self._number(
            portfolio.get("available_balance_usd"),
            "portfolio.available_balance_usd",
        )
        current_exposure = self._number(
            portfolio.get("current_exposure_usd"),
            "portfolio.current_exposure_usd",
        )
        daily_pnl = self._number(
            portfolio.get("daily_pnl_usd"),
            "portfolio.daily_pnl_usd",
        )

        if equity <= 0:
            raise RiskCommandError(
                "Portfolio equity must be positive."
            )

        if available_balance < 0 or current_exposure < 0:
            raise RiskCommandError(
                "Portfolio balance and exposure cannot be negative."
            )

        if available_balance > equity:
            raise RiskCommandError(
                "Available balance cannot exceed portfolio equity."
            )

        if current_exposure > equity:
            raise RiskCommandError(
                "Current exposure cannot exceed portfolio equity."
            )

        daily_loss_limit = (
            equity * self.config.max_daily_loss_pct / 100
        )

        if daily_pnl <= -daily_loss_limit:
            reasons.append("daily_loss_limit_reached")

        if reasons:
            return self._reject(
                reasons,
                token_address=token_address,
                strategy_score=score,
                price_drift_pct=round(price_drift_pct, 4),
            )

        # 6. Position sizing.
        exit_plan = self._require_dict(
            signal.get("exit_plan"),
            "Signal exit plan",
        )

        stop_loss_pct = self._number(
            exit_plan.get("stop_loss_pct"),
            "exit_plan.stop_loss_pct",
        )
        take_profit_pct = self._number(
            exit_plan.get("take_profit_pct"),
            "exit_plan.take_profit_pct",
        )

        if (
            stop_loss_pct <= 0
            or take_profit_pct <= stop_loss_pct
            or stop_loss_pct >= 100
        ):
            raise RiskCommandError(
                "Invalid stop-loss or take-profit configuration."
            )

        risk_budget = (
            equity
            * self.config.max_risk_per_trade_pct
            / 100
        )

        loss_fraction = stop_loss_pct / 100

        notional_by_risk = risk_budget / loss_fraction
        maximum_position = (
            equity * self.config.max_position_pct / 100
        )
        maximum_exposure = (
            equity * self.config.max_total_exposure_pct / 100
        )

        remaining_exposure = max(
            maximum_exposure - current_exposure,
            0.0,
        )

        liquidity_cap = (
            liquidity * self.config.max_pool_liquidity_fraction
        )

        notional = min(
            notional_by_risk,
            maximum_position,
            available_balance,
            remaining_exposure,
            liquidity_cap,
        )

        if notional <= 0:
            return self._reject(
                ["no_remaining_position_capacity"],
                token_address=token_address,
            )

        estimated_quantity = notional / entry_price
        estimated_stop_price = (
            entry_price * (1 - loss_fraction)
        )
        estimated_take_profit_price = (
            entry_price * (1 + take_profit_pct / 100)
        )

        estimated_loss = notional * loss_fraction

        return {
            "decision": "APPROVE",
            "approved": True,
            "execution_authorized": False,
            "reasons": [
                "All configured risk checks passed."
            ],
            "token_address": token_address,
            "strategy_score": score,
            "price_drift_pct": round(price_drift_pct, 4),
            "position": {
                "side": "BUY",
                "notional_usd": round(notional, 8),
                "estimated_quantity": round(
                    estimated_quantity, 12
                ),
                "reference_entry_price_usd": entry_price,
                "estimated_stop_loss_price_usd": (
                    estimated_stop_price
                ),
                "estimated_take_profit_price_usd": (
                    estimated_take_profit_price
                ),
                "risk_budget_usd": round(risk_budget, 8),
                "estimated_loss_at_stop_usd": round(
                    estimated_loss, 8
                ),
                "liquidity_cap_usd": round(liquidity_cap, 8),
                "maximum_position_usd": round(
                    maximum_position, 8
                ),
                "remaining_exposure_capacity_usd": round(
                    remaining_exposure, 8
                ),
            },
            "audit": {
                "risk_config": {
                    "max_risk_per_trade_pct": (
                        self.config.max_risk_per_trade_pct
                    ),
                    "max_position_pct": (
                        self.config.max_position_pct
                    ),
                    "max_total_exposure_pct": (
                        self.config.max_total_exposure_pct
                    ),
                    "max_daily_loss_pct": (
                        self.config.max_daily_loss_pct
                    ),
                    "max_slippage_pct": (
                        self.config.max_slippage_pct
                    ),
                    "max_price_impact_pct": (
                        self.config.max_price_impact_pct
                    ),
                },
                "market_observed_at": market_time.isoformat(),
                "signal_created_at": signal_time.isoformat(),
                "safety_checked_at": safety_time.isoformat(),
            },
        }
