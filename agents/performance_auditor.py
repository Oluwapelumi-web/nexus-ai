from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any


class PerformanceAuditorError(Exception):
    """Raised when the auditor receives invalid source data."""


@dataclass(frozen=True)
class PerformanceAuditorConfig:
    max_market_data_age_seconds: float = 60.0
    comparison_tolerance_usd: float = 0.000001

    def __post_init__(self):
        for field in (
            "max_market_data_age_seconds",
            "comparison_tolerance_usd",
        ):
            value = getattr(self, field)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                or value <= 0
            ):
                raise PerformanceAuditorError(
                    f"Invalid auditor configuration: {field}"
                )


class PerformanceAuditor:
    """
    Read-only performance analysis for the NEXUS paper executor.

    The auditor never creates, changes, or closes orders or positions.
    It independently calculates completed-trade P&L from the ledger.
    """

    def __init__(
        self,
        config: PerformanceAuditorConfig | None = None,
    ):
        self.config = config or PerformanceAuditorConfig()

    @staticmethod
    def _number(value: Any, field: str) -> float:
        if isinstance(value, bool):
            raise PerformanceAuditorError(
                f"Invalid numeric field: {field}"
            )

        try:
            result = float(value)
        except (TypeError, ValueError) as exc:
            raise PerformanceAuditorError(
                f"Invalid or missing numeric field: {field}"
            ) from exc

        if not isfinite(result):
            raise PerformanceAuditorError(
                f"Non-finite numeric field: {field}"
            )

        return result

    @staticmethod
    def _timestamp(value: Any, field: str) -> datetime:
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                )
            except ValueError as exc:
                raise PerformanceAuditorError(
                    f"Invalid timestamp: {field}"
                ) from exc

        if (
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() is None
        ):
            raise PerformanceAuditorError(
                f"Missing or timezone-naive timestamp: {field}"
            )

        return value.astimezone(timezone.utc)

    @staticmethod
    def _money(value: float) -> float:
        return round(value, 8)

    def _close_enough(self, first: float, second: float) -> bool:
        return abs(first - second) <= (
            self.config.comparison_tolerance_usd
        )

    def audit(
        self,
        executor,
        market_snapshots: dict | None = None,
        now: datetime | None = None,
    ) -> dict:
        if not callable(getattr(executor, "get_trade_history", None)):
            raise PerformanceAuditorError(
                "Executor must provide get_trade_history()."
            )

        if not callable(getattr(executor, "get_portfolio", None)):
            raise PerformanceAuditorError(
                "Executor must provide get_portfolio()."
            )

        now = self._timestamp(
            now or datetime.now(timezone.utc),
            "now",
        )

        if market_snapshots is None:
            market_snapshots = {}

        if not isinstance(market_snapshots, dict):
            raise PerformanceAuditorError(
                "market_snapshots must be a dictionary."
            )

        trades = executor.get_trade_history()
        portfolio = executor.get_portfolio()

        if not isinstance(trades, list):
            raise PerformanceAuditorError(
                "Executor trade history must be a list."
            )

        if not isinstance(portfolio, dict):
            raise PerformanceAuditorError(
                "Executor portfolio must be a dictionary."
            )

        # Work on copies. The auditor must not mutate executor records.
        trades = deepcopy(trades)
        portfolio = deepcopy(portfolio)

        errors = []
        warnings = []

        if portfolio.get("mode") != "paper":
            errors.append("Executor portfolio is not in paper mode.")

        if portfolio.get("live_execution_enabled") is not False:
            errors.append("Live execution must remain disabled.")

        starting_balance = self._number(
            portfolio.get("starting_balance_usd"),
            "portfolio.starting_balance_usd",
        )
        reported_cash = self._number(
            portfolio.get("cash_balance_usd"),
            "portfolio.cash_balance_usd",
        )
        baseline_adjustments = portfolio.get("baseline_adjustments", [])
        if not isinstance(baseline_adjustments, list):
            raise PerformanceAuditorError(
                "Portfolio baseline_adjustments must be a list."
            )
        net_baseline_adjustment = 0.0
        for index, adjustment in enumerate(baseline_adjustments):
            if not isinstance(adjustment, dict):
                errors.append(f"Baseline adjustment {index} is not a dictionary.")
                continue
            delta = self._number(
                adjustment.get("delta_usd"),
                f"baseline_adjustments[{index}].delta_usd",
            )
            net_baseline_adjustment += delta
            if adjustment.get("treated_as_trading_pnl") is True or adjustment.get("treated_as_deposit") is True:
                errors.append(
                    f"Baseline adjustment {index} must not be treated as trading P&L or deposit."
                )

        if starting_balance <= 0 or reported_cash < 0:
            errors.append("Portfolio starting balance or cash is invalid.")

        trade_ids = set()
        grouped = defaultdict(list)
        total_trading_fees = 0.0
        total_network_fees = 0.0

        for index, trade in enumerate(trades):
            if not isinstance(trade, dict):
                errors.append(f"Trade {index} is not a dictionary.")
                continue

            order_id = trade.get("order_id")
            position_id = trade.get("position_id")
            side = trade.get("side")

            if not isinstance(order_id, str) or not order_id:
                errors.append(f"Trade {index} has no valid order ID.")
                continue

            if order_id in trade_ids:
                errors.append(f"Duplicate order ID: {order_id}")
                continue

            trade_ids.add(order_id)

            if not isinstance(position_id, str) or not position_id:
                errors.append(f"Order {order_id} has no position ID.")
                continue

            if side not in ("BUY", "SELL"):
                errors.append(f"Order {order_id} has an invalid side.")
                continue

            if trade.get("status") != "FILLED":
                errors.append(f"Order {order_id} is not marked FILLED.")

            if trade.get("mode") != "paper":
                errors.append(f"Order {order_id} is not a paper order.")

            if not isinstance(trade.get("token_address"), str):
                errors.append(f"Order {order_id} has no token address.")

            try:
                filled_at = self._timestamp(
                    trade.get("filled_at"),
                    f"{order_id}.filled_at",
                )
                quantity = self._number(
                    trade.get("quantity"),
                    f"{order_id}.quantity",
                )
                fill_price = self._number(
                    trade.get("fill_price_usd"),
                    f"{order_id}.fill_price_usd",
                )
                trading_fee = self._number(
                    trade.get("trading_fee_usd"),
                    f"{order_id}.trading_fee_usd",
                )
                network_fee = self._number(
                    trade.get("network_fee_usd"),
                    f"{order_id}.network_fee_usd",
                )

                if filled_at > now:
                    errors.append(
                        f"Order {order_id} has a future fill timestamp."
                    )

                if min(quantity, fill_price) <= 0:
                    errors.append(
                        f"Order {order_id} has invalid quantity or price."
                    )

                if min(trading_fee, network_fee) < 0:
                    errors.append(
                        f"Order {order_id} has negative fees."
                    )

                if side == "BUY":
                    notional = self._number(
                        trade.get("notional_usd"),
                        f"{order_id}.notional_usd",
                    )
                    total_cost = self._number(
                        trade.get("total_cost_usd"),
                        f"{order_id}.total_cost_usd",
                    )

                    if not self._close_enough(
                        notional, quantity * fill_price
                    ):
                        errors.append(
                            f"Order {order_id} BUY notional does not reconcile."
                        )

                    if not self._close_enough(
                        total_cost,
                        notional + trading_fee + network_fee,
                    ):
                        errors.append(
                            f"Order {order_id} BUY costs do not reconcile."
                        )

                else:
                    gross = self._number(
                        trade.get("gross_proceeds_usd"),
                        f"{order_id}.gross_proceeds_usd",
                    )
                    net = self._number(
                        trade.get("net_proceeds_usd"),
                        f"{order_id}.net_proceeds_usd",
                    )

                    if not self._close_enough(
                        gross, quantity * fill_price
                    ):
                        errors.append(
                            f"Order {order_id} SELL proceeds do not reconcile."
                        )

                    if not self._close_enough(
                        net, gross - trading_fee - network_fee
                    ):
                        errors.append(
                            f"Order {order_id} SELL costs do not reconcile."
                        )

                total_trading_fees += trading_fee
                total_network_fees += network_fee

                grouped[position_id].append({
                    "trade": trade,
                    "filled_at": filled_at,
                    "quantity": quantity,
                    "price": fill_price,
                    "trading_fee": trading_fee,
                    "network_fee": network_fee,
                })

            except PerformanceAuditorError as exc:
                errors.append(str(exc))

        completed = []
        open_records = {}
        expected_cash = starting_balance
        strategy_groups = defaultdict(list)

        for position_id, records in grouped.items():
            buys = [
                item for item in records
                if item["trade"]["side"] == "BUY"
            ]
            sells = [
                item for item in records
                if item["trade"]["side"] == "SELL"
            ]

            if len(buys) != 1 or len(sells) > 1:
                errors.append(
                    f"Position {position_id} has an invalid BUY/SELL order count."
                )
                continue

            buy = buys[0]
            buy_trade = buy["trade"]

            expected_cash -= self._number(
                buy_trade.get("total_cost_usd"),
                f"{position_id}.total_cost_usd",
            )

            if not sells:
                open_records[position_id] = buy
                continue

            sell = sells[0]
            sell_trade = sell["trade"]

            expected_cash += self._number(
                sell_trade.get("net_proceeds_usd"),
                f"{position_id}.net_proceeds_usd",
            )

            if sell["filled_at"] < buy["filled_at"]:
                errors.append(
                    f"Position {position_id} was sold before it was bought."
                )

            if (
                sell_trade.get("token_address")
                != buy_trade.get("token_address")
            ):
                errors.append(
                    f"Position {position_id} changes token between BUY and SELL."
                )

            if not self._close_enough(
                buy["quantity"], sell["quantity"]
            ):
                errors.append(
                    f"Position {position_id} BUY/SELL quantities differ."
                )

            if (
                buy_trade.get("quantity_base_units")
                != sell_trade.get("quantity_base_units")
            ):
                errors.append(
                    f"Position {position_id} base-unit quantities differ."
                )

            pnl = (
                self._number(
                    sell_trade.get("net_proceeds_usd"),
                    f"{position_id}.net_proceeds_usd",
                )
                - self._number(
                    buy_trade.get("total_cost_usd"),
                    f"{position_id}.total_cost_usd",
                )
            )

            recorded_pnl = self._number(
                sell_trade.get("realized_pnl_usd"),
                f"{position_id}.realized_pnl_usd",
            )

            if not self._close_enough(pnl, recorded_pnl):
                errors.append(
                    f"Position {position_id} recorded P&L does not reconcile."
                )

            strategy_id = buy_trade.get("strategy_id")
            if strategy_id:
                strategy_groups[strategy_id].append(pnl)

            completed.append({
                "position_id": position_id,
                "token_address": buy_trade.get("token_address"),
                "strategy_id": strategy_id,
                "opened_at": buy["filled_at"],
                "closed_at": sell["filled_at"],
                "entry_cost_usd": self._number(
                    buy_trade.get("total_cost_usd"),
                    f"{position_id}.total_cost_usd",
                ),
                "net_exit_proceeds_usd": self._number(
                    sell_trade.get("net_proceeds_usd"),
                    f"{position_id}.net_proceeds_usd",
                ),
                "realized_pnl_usd": pnl,
                "total_fees_usd": (
                    buy["trading_fee"]
                    + buy["network_fee"]
                    + sell["trading_fee"]
                    + sell["network_fee"]
                ),
            })

        positions = portfolio.get("open_positions", [])

        if not isinstance(positions, list):
            raise PerformanceAuditorError(
                "Portfolio open_positions must be a list."
            )

        portfolio_positions = {}
        for position in positions:
            if not isinstance(position, dict):
                errors.append("Portfolio contains an invalid position record.")
                continue

            position_id = position.get("position_id")
            if not isinstance(position_id, str) or not position_id:
                errors.append("Portfolio position has no valid ID.")
                continue

            if position_id in portfolio_positions:
                errors.append(
                    f"Duplicate portfolio position: {position_id}"
                )
                continue

            portfolio_positions[position_id] = position

        if set(portfolio_positions) != set(open_records):
            errors.append(
                "Open positions do not reconcile with the BUY/SELL ledger."
            )

        open_market_value = 0.0
        unrealized_pnl = 0.0
        valuation_complete = True
        open_position_reports = []

        for position_id, buy in open_records.items():
            position = portfolio_positions.get(position_id)
            if position is None:
                valuation_complete = False
                continue

            trade = buy["trade"]

            if position.get("status") != "OPEN":
                errors.append(
                    f"Position {position_id} is not marked OPEN."
                )

            if position.get("token_address") != trade.get("token_address"):
                errors.append(
                    f"Position {position_id} token does not match its BUY order."
                )

            if not self._close_enough(
                self._number(
                    position.get("quantity"),
                    f"{position_id}.position_quantity",
                ),
                buy["quantity"],
            ):
                errors.append(
                    f"Position {position_id} quantity does not match its BUY order."
                )

            if not self._close_enough(
                self._number(
                    position.get("total_entry_cost_usd"),
                    f"{position_id}.entry_cost",
                ),
                self._number(
                    trade.get("total_cost_usd"),
                    f"{position_id}.buy_total_cost",
                ),
            ):
                errors.append(
                    f"Position {position_id} entry cost does not reconcile."
                )

            snapshot = market_snapshots.get(
                trade.get("token_address")
            )

            report = {
                "position_id": position_id,
                "token_address": trade.get("token_address"),
                "quantity": buy["quantity"],
                "entry_cost_usd": self._money(
                    self._number(
                        trade.get("total_cost_usd"),
                        f"{position_id}.entry_cost",
                    )
                ),
                "market_value_usd": None,
                "unrealized_pnl_usd": None,
                "valuation_status": "UNAVAILABLE",
            }

            if snapshot is None:
                valuation_complete = False
                warnings.append(
                    f"No market snapshot supplied for {position_id}."
                )
                open_position_reports.append(report)
                continue

            if not isinstance(snapshot, dict):
                valuation_complete = False
                warnings.append(
                    f"Invalid market snapshot for {position_id}."
                )
                open_position_reports.append(report)
                continue

            try:
                price = self._number(
                    snapshot.get("price_usd"),
                    f"{position_id}.market_price",
                )
                observed_at = self._timestamp(
                    snapshot.get("observed_at"),
                    f"{position_id}.observed_at",
                )

                age = (now - observed_at).total_seconds()

                if price <= 0 or age < 0:
                    raise PerformanceAuditorError(
                        "Market price or timestamp is invalid."
                    )

                if age > self.config.max_market_data_age_seconds:
                    raise PerformanceAuditorError(
                        "Market snapshot is stale."
                    )

                market_value = buy["quantity"] * price
                position_unrealized = (
                    market_value - report["entry_cost_usd"]
                )

                open_market_value += market_value
                unrealized_pnl += position_unrealized

                report.update({
                    "market_value_usd": self._money(market_value),
                    "unrealized_pnl_usd": self._money(
                        position_unrealized
                    ),
                    "valuation_status": "VALUED",
                })

            except PerformanceAuditorError as exc:
                valuation_complete = False
                warnings.append(
                    f"{position_id}: {exc}"
                )

            open_position_reports.append(report)

        if not self._close_enough(
            expected_cash, reported_cash
        ):
            errors.append(
                "Executor cash balance does not reconcile with its trade ledger."
            )

        if len(positions) != portfolio.get("open_position_count"):
            errors.append(
                "Open position count does not match portfolio records."
            )

        # Calculate completed-trade statistics.
        pnls = [item["realized_pnl_usd"] for item in completed]
        winners = [pnl for pnl in pnls if pnl > 0]
        losers = [pnl for pnl in pnls if pnl < 0]

        total_realized = sum(pnls)
        gross_profit = sum(winners)
        gross_loss = abs(sum(losers))

        profit_factor = (
            gross_profit / gross_loss
            if gross_loss > 0
            else None
        )

        # Closed-trade equity curve. It intentionally does not claim
        # to capture intratrade drawdown or historical open-position prices.
        equity = starting_balance
        peak = starting_balance
        max_drawdown = 0.0
        max_drawdown_pct = 0.0
        equity_curve = [{
            "timestamp": None,
            "equity_usd": self._money(equity),
        }]

        for item in sorted(
            completed,
            key=lambda record: record["closed_at"],
        ):
            equity += item["realized_pnl_usd"]
            peak = max(peak, equity)
            drawdown = peak - equity
            drawdown_pct = (
                drawdown / peak * 100 if peak > 0 else 0.0
            )

            max_drawdown = max(max_drawdown, drawdown)
            max_drawdown_pct = max(
                max_drawdown_pct, drawdown_pct
            )

            equity_curve.append({
                "timestamp": item["closed_at"].isoformat(),
                "equity_usd": self._money(equity),
            })

        strategy_performance = {}
        for strategy_id, results in strategy_groups.items():
            strategy_performance[strategy_id] = {
                "closed_trades": len(results),
                "realized_pnl_usd": self._money(sum(results)),
                "wins": sum(1 for value in results if value > 0),
                "losses": sum(1 for value in results if value < 0),
            }

        strategy_attribution_available = bool(strategy_groups)
        if completed and not strategy_attribution_available:
            warnings.append(
                "Strategy IDs are not recorded on executor orders; "
                "strategy-level attribution is unavailable."
            )

        total_fees = total_trading_fees + total_network_fees

        if not valuation_complete:
            total_equity = None
            total_unrealized = None
        else:
            total_equity = reported_cash + open_market_value
            total_unrealized = unrealized_pnl

        integrity_ok = not errors

        return {
            "status": "COMPLETE" if integrity_ok else "INTEGRITY_FAILED",
            "mode": "paper",
            "live_execution_enabled": False,
            "generated_at": now.isoformat(),
            "data_integrity": {
                "passed": integrity_ok,
                "errors": errors,
                "warnings": warnings,
            },
            "summary": {
                "starting_balance_usd": self._money(starting_balance),
                "cash_balance_usd": self._money(reported_cash),
                "total_equity_usd": (
                    self._money(total_equity)
                    if total_equity is not None else None
                ),
                "completed_trades": len(completed),
                "open_positions": len(open_records),
                "winning_trades": len(winners),
                "losing_trades": len(losers),
                "breakeven_trades": sum(
                    1 for pnl in pnls if pnl == 0
                ),
                "win_rate_pct": (
                    round(len(winners) / len(completed) * 100, 4)
                    if completed else 0.0
                ),
                "realized_pnl_usd": self._money(total_realized),
                "unrealized_pnl_usd": (
                    self._money(total_unrealized)
                    if total_unrealized is not None else None
                ),
                "gross_profit_usd": self._money(gross_profit),
                "gross_loss_usd": self._money(gross_loss),
                "average_win_usd": (
                    self._money(sum(winners) / len(winners))
                    if winners else 0.0
                ),
                "average_loss_usd": (
                    self._money(sum(losers) / len(losers))
                    if losers else 0.0
                ),
                "profit_factor": (
                    round(profit_factor, 6)
                    if profit_factor is not None else None
                ),
                "total_trading_fees_usd": self._money(
                    total_trading_fees
                ),
                "total_network_fees_usd": self._money(
                    total_network_fees
                ),
                "total_fees_usd": self._money(total_fees),
                "max_closed_trade_drawdown_usd": self._money(
                    max_drawdown
                ),
                "max_closed_trade_drawdown_pct": round(
                    max_drawdown_pct, 6
                ),
                "valuation_complete": valuation_complete,
                "strategy_attribution_available": (
                    strategy_attribution_available
                ),
                "baseline_adjustment_count": len(baseline_adjustments),
                "net_baseline_adjustment_usd": self._money(
                    net_baseline_adjustment
                ),
            },
            "baseline_adjustments": deepcopy(baseline_adjustments),
            "open_positions": open_position_reports,
            "completed_trades": [
                {
                    **{
                        key: value
                        for key, value in item.items()
                        if key not in ("opened_at", "closed_at")
                    },
                    "opened_at": item["opened_at"].isoformat(),
                    "closed_at": item["closed_at"].isoformat(),
                }
                for item in completed
            ],
            "strategy_performance": strategy_performance,
            "equity_curve": equity_curve,
        }
