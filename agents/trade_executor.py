from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from math import floor, isfinite
from typing import Any
from uuid import uuid4

from config.settings import settings


class TradeExecutorError(Exception):
    """Raised when a paper execution request is invalid."""


@dataclass(frozen=True)
class TradeExecutorConfig:
    max_quote_age_seconds: float = 15.0
    max_execution_slippage_pct: float = 3.0
    max_price_drift_pct: float = 1.0
    maximum_token_decimals: int = 18

    def __post_init__(self):
        for field in (
            "max_quote_age_seconds",
            "max_execution_slippage_pct",
            "max_price_drift_pct",
        ):
            value = getattr(self, field)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                or value <= 0
            ):
                raise TradeExecutorError(
                    f"Invalid executor configuration: {field}"
                )

        if (
            isinstance(self.maximum_token_decimals, bool)
            or not isinstance(self.maximum_token_decimals, int)
            or not 0 <= self.maximum_token_decimals <= 18
        ):
            raise TradeExecutorError(
                "Maximum token decimals must be between 0 and 18."
            )


class PaperTradeExecutor:
    """
    In-memory paper execution engine.

    This class never connects to an exchange, wallet, Solana RPC,
    or transaction-signing service. It cannot execute live trades.

    Entry requires an APPROVE result from Risk Command.
    """

    MODE = "paper"
    LIVE_EXECUTION_ENABLED = False

    def __init__(
        self,
        starting_balance_usd: float | None = None,
        config: TradeExecutorConfig | None = None,
    ):
        self.config = config or TradeExecutorConfig()
        if starting_balance_usd is None:
            starting_balance_usd = settings.paper_starting_balance
        self.starting_balance_usd = self._number(
            starting_balance_usd,
            "starting_balance_usd",
        )

        if self.starting_balance_usd <= 0:
            raise TradeExecutorError(
                "Starting balance must be positive."
            )

        self.cash_balance_usd = self.starting_balance_usd
        self.positions: dict[str, dict] = {}
        self.orders: dict[str, dict] = {}
        self.trades: list[dict] = []
        self.idempotency_records: dict[str, dict] = {}
        self.baseline_adjustments: list[dict] = []

    def reconcile_starting_balance(
        self,
        target_starting_balance_usd: float,
        *,
        now: datetime | None = None,
    ) -> dict | None:
        """
        Reconcile the paper account baseline to the configured starting balance.

        Empty accounts are reconciled directly. Active accounts with financial
        history preserve all trades, positions, and P&L while adjusting cash
        by the baseline delta and recording an explicit non-P&L audit entry.
        """
        target_starting = self._number(
            target_starting_balance_usd,
            "target_starting_balance_usd",
        )
        if target_starting <= 0:
            raise TradeExecutorError("Starting balance must be positive.")

        current_starting = self.starting_balance_usd
        if abs(target_starting - current_starting) <= 1e-9:
            return None

        now = self._timestamp(
            now or datetime.now(timezone.utc),
            "now",
        )
        has_activity = bool(
            self.positions
            or self.orders
            or self.trades
            or self.idempotency_records
            or abs(self.cash_balance_usd - current_starting) > 1e-9
        )

        delta = target_starting - current_starting
        new_cash = self.cash_balance_usd + delta
        if new_cash < 0:
            raise TradeExecutorError(
                "Configured starting balance would reduce cash balance below zero for an active account."
            )

        adjustment = {
            "adjustment_id": str(uuid4()),
            "adjustment_type": (
                "ACTIVE_ACCOUNT_BASELINE_ADJUSTMENT"
                if has_activity
                else "EMPTY_ACCOUNT_RECONCILIATION"
            ),
            "previous_starting_balance_usd": current_starting,
            "new_starting_balance_usd": target_starting,
            "delta_usd": round(delta, 8),
            "previous_cash_balance_usd": round(self.cash_balance_usd, 8),
            "new_cash_balance_usd": round(new_cash, 8),
            "recorded_at": now.isoformat(),
            "reason": (
                "Adjusted baseline for active paper account while preserving financial history."
                if has_activity
                else "Reconciled empty paper account to configured PAPER_STARTING_BALANCE."
            ),
            "treated_as_trading_pnl": False,
            "treated_as_deposit": False,
        }

        self.starting_balance_usd = target_starting
        self.cash_balance_usd = new_cash
        self.baseline_adjustments.append(adjustment)
        return deepcopy(adjustment)

    @staticmethod
    def _number(value: Any, field: str) -> float:
        if isinstance(value, bool):
            raise TradeExecutorError(
                f"Invalid numeric field: {field}"
            )

        try:
            result = float(value)
        except (TypeError, ValueError) as exc:
            raise TradeExecutorError(
                f"Invalid or missing numeric field: {field}"
            ) from exc

        if not isfinite(result):
            raise TradeExecutorError(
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
                raise TradeExecutorError(
                    f"Invalid timestamp: {field}"
                ) from exc

        if (
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() is None
        ):
            raise TradeExecutorError(
                f"Missing or timezone-naive timestamp: {field}"
            )

        return value.astimezone(timezone.utc)

    @staticmethod
    def _require_dict(value: Any, field: str) -> dict:
        if not isinstance(value, dict):
            raise TradeExecutorError(
                f"{field} must be a dictionary."
            )
        return value

    @staticmethod
    def _require_key(value: Any) -> str:
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 128
        ):
            raise TradeExecutorError(
                "A non-empty idempotency key of at most 128 characters is required."
            )
        return value.strip()

    def _validate_quote(
        self,
        market: dict,
        token_address: str,
        reference_price: float,
        now: datetime,
        side: str,
        enforce_price_drift: bool = True,
    ) -> tuple[float, float, float, float, int]:
        if market.get("chain") != "solana":
            raise TradeExecutorError(
                "Paper executor currently supports Solana tokens only."
            )

        if market.get("token_address") != token_address:
            raise TradeExecutorError(
                "Execution quote token does not match the approved token."
            )

        quote_time = self._timestamp(
            market.get("observed_at"),
            "market.observed_at",
        )

        quote_age = (now - quote_time).total_seconds()

        if quote_age < 0:
            raise TradeExecutorError(
                "Execution quote timestamp is in the future."
            )

        if quote_age > self.config.max_quote_age_seconds:
            raise TradeExecutorError(
                "Execution quote is stale."
            )

        price = self._number(
            market.get("price_usd"),
            "market.price_usd",
        )
        slippage = self._number(
            market.get("slippage_pct"),
            "market.slippage_pct",
        )
        fee_pct = self._number(
            market.get("fee_pct"),
            "market.fee_pct",
        )
        network_fee = self._number(
            market.get("network_fee_usd"),
            "market.network_fee_usd",
        )
        decimals = market.get("token_decimals")

        if price <= 0:
            raise TradeExecutorError(
                "Execution price must be positive."
            )

        if slippage < 0 or fee_pct < 0 or network_fee < 0:
            raise TradeExecutorError(
                "Slippage, fees and network costs cannot be negative."
            )

        if slippage > self.config.max_execution_slippage_pct:
            raise TradeExecutorError(
                "Execution slippage exceeds the configured limit."
            )

        if (
            isinstance(decimals, bool)
            or not isinstance(decimals, int)
            or not 0 <= decimals <= self.config.maximum_token_decimals
        ):
            raise TradeExecutorError(
                "Invalid or unsupported token decimals."
            )

        drift = abs(price - reference_price) / reference_price * 100

        if (
            enforce_price_drift
            and drift > self.config.max_price_drift_pct
        ):
            raise TradeExecutorError(
                "Execution price has moved beyond the approved limit."
            )

        # Apply adverse slippage: buys pay more; sells receive less.
        if side == "BUY":
            fill_price = price * (1 + slippage / 100)
        else:
            fill_price = price * (1 - slippage / 100)

        if fill_price <= 0:
            raise TradeExecutorError(
                "Calculated fill price is invalid."
            )

        return fill_price, slippage, fee_pct, network_fee, decimals

    def _existing_order(
        self,
        key: str,
        fingerprint: tuple,
    ) -> dict | None:
        existing = self.idempotency_records.get(key)

        if existing is None:
            return None

        if existing["fingerprint"] != fingerprint:
            raise TradeExecutorError(
                "Idempotency key was already used for a different request."
            )

        return deepcopy(existing["result"])

    def execute_entry(
        self,
        risk_approval: dict,
        market_snapshot: dict,
        idempotency_key: str,
        now: datetime | None = None,
        cycle_id: str | None = None,
    ) -> dict:
        risk = self._require_dict(
            risk_approval, "Risk approval"
        )
        market = self._require_dict(
            market_snapshot, "Market snapshot"
        )
        key = self._require_key(idempotency_key)
        if cycle_id is not None and (not isinstance(cycle_id, str) or not cycle_id.strip()):
            raise TradeExecutorError("Cycle ID must be a non-empty string when provided.")
        cycle_id = cycle_id.strip() if isinstance(cycle_id, str) else None
        now = self._timestamp(
            now or datetime.now(timezone.utc),
            "now",
        )

        if (
            risk.get("decision") != "APPROVE"
            or risk.get("approved") is not True
        ):
            raise TradeExecutorError(
                "Entry rejected: Risk Command approval is required."
            )

        if risk.get("execution_authorized") is not False:
            raise TradeExecutorError(
                "Risk approval has an invalid execution authorization state."
            )

        token_address = risk.get("token_address")

        if (
            not isinstance(token_address, str)
            or not token_address.strip()
        ):
            raise TradeExecutorError(
                "Risk approval has no valid token address."
            )

        position = self._require_dict(
            risk.get("position"), "Approved position"
        )

        notional = self._number(
            position.get("notional_usd"),
            "position.notional_usd",
        )
        reference_price = self._number(
            position.get("reference_entry_price_usd"),
            "position.reference_entry_price_usd",
        )

        if notional <= 0 or reference_price <= 0:
            raise TradeExecutorError(
                "Approved position size and reference price must be positive."
            )

        fingerprint = (
            "ENTRY",
            token_address,
            notional,
            reference_price,
        )

        previous = self._existing_order(key, fingerprint)
        if previous is not None:
            return previous

        fill_price, slippage, fee_pct, network_fee, decimals = (
            self._validate_quote(
                market,
                token_address,
                reference_price,
                now,
                "BUY",
            )
        )

        quantity_scale = 10 ** decimals
        quantity_base_units = floor(
            (notional / fill_price) * quantity_scale
        )

        if quantity_base_units <= 0:
            raise TradeExecutorError(
                "Order quantity is below the smallest supported token unit."
            )

        quantity = quantity_base_units / quantity_scale
        actual_notional = quantity * fill_price
        trading_fee = actual_notional * fee_pct / 100
        total_cost = actual_notional + trading_fee + network_fee

        if total_cost > self.cash_balance_usd:
            raise TradeExecutorError(
                "Insufficient paper cash balance after fees and network costs."
            )

        position_id = str(uuid4())
        order_id = str(uuid4())

        self.cash_balance_usd -= total_cost

        opened_position = {
            "position_id": position_id,
            "token_address": token_address,
            "chain": "solana",
            "side": "LONG",
            "quantity": quantity,
            "quantity_base_units": quantity_base_units,
            "token_decimals": decimals,
            "entry_price_usd": fill_price,
            "entry_notional_usd": actual_notional,
            "trading_fee_usd": trading_fee,
            "network_fee_usd": network_fee,
            "total_entry_cost_usd": total_cost,
            "status": "OPEN",
            "opened_at": now.isoformat(),
            "mode": self.MODE,
            "cycle_id": cycle_id,
        }

        self.positions[position_id] = opened_position

        order = {
            "order_id": order_id,
            "position_id": position_id,
            "idempotency_key": key,
            "token_address": token_address,
            "side": "BUY",
            "status": "FILLED",
            "fill_price_usd": fill_price,
            "quantity": quantity,
            "quantity_base_units": quantity_base_units,
            "notional_usd": actual_notional,
            "slippage_pct": slippage,
            "trading_fee_usd": trading_fee,
            "network_fee_usd": network_fee,
            "total_cost_usd": total_cost,
            "filled_at": now.isoformat(),
            "mode": self.MODE,
            "cycle_id": cycle_id,
            "originating_cycle_id": cycle_id,
        }

        self.orders[order_id] = order
        self.trades.append(deepcopy(order))

        result = {
            "status": "FILLED",
            "mode": self.MODE,
            "live_execution_enabled": False,
            "order": deepcopy(order),
            "position": deepcopy(opened_position),
            "cash_balance_usd": round(
                self.cash_balance_usd, 8
            ),
        }

        self.idempotency_records[key] = {
            "fingerprint": fingerprint,
            "result": deepcopy(result),
        }

        return result

    def close_position(
        self,
        position_id: str,
        market_snapshot: dict,
        idempotency_key: str,
        now: datetime | None = None,
        cycle_id: str | None = None,
    ) -> dict:
        market = self._require_dict(
            market_snapshot, "Market snapshot"
        )
        key = self._require_key(idempotency_key)
        if cycle_id is not None and (not isinstance(cycle_id, str) or not cycle_id.strip()):
            raise TradeExecutorError("Cycle ID must be a non-empty string when provided.")
        cycle_id = cycle_id.strip() if isinstance(cycle_id, str) else None
        now = self._timestamp(
            now or datetime.now(timezone.utc),
            "now",
        )

        position = self.positions.get(position_id)

        if position is None:
            raise TradeExecutorError(
                "Position does not exist."
            )

        token_address = position["token_address"]
        reference_price = position["entry_price_usd"]

        fingerprint = (
            "CLOSE",
            position_id,
            token_address,
            position["quantity_base_units"],
        )

        previous = self._existing_order(key, fingerprint)
        if previous is not None:
            return previous

        if position["status"] != "OPEN":
            raise TradeExecutorError(
                "Position is not open."
            )

        fill_price, slippage, fee_pct, network_fee, decimals = (
            self._validate_quote(
                market,
                token_address,
                reference_price,
                now,
                "SELL",
                enforce_price_drift=False,
            )
        )

        if decimals != position["token_decimals"]:
            raise TradeExecutorError(
                "Token decimals do not match the open position."
            )

        quantity = position["quantity"]
        gross_proceeds = quantity * fill_price
        trading_fee = gross_proceeds * fee_pct / 100
        net_proceeds = gross_proceeds - trading_fee - network_fee

        if net_proceeds < 0:
            raise TradeExecutorError(
                "Closing costs exceed sale proceeds."
            )

        pnl = net_proceeds - position["total_entry_cost_usd"]

        order_id = str(uuid4())

        self.cash_balance_usd += net_proceeds

        position["status"] = "CLOSED"
        position["closed_at"] = now.isoformat()
        position["exit_price_usd"] = fill_price
        position["gross_exit_proceeds_usd"] = gross_proceeds
        position["exit_trading_fee_usd"] = trading_fee
        position["exit_network_fee_usd"] = network_fee
        position["net_exit_proceeds_usd"] = net_proceeds
        position["realized_pnl_usd"] = pnl
        if cycle_id is not None:
            position["closed_by_cycle_id"] = cycle_id

        order = {
            "order_id": order_id,
            "position_id": position_id,
            "idempotency_key": key,
            "token_address": token_address,
            "side": "SELL",
            "status": "FILLED",
            "fill_price_usd": fill_price,
            "quantity": quantity,
            "quantity_base_units": position["quantity_base_units"],
            "gross_proceeds_usd": gross_proceeds,
            "trading_fee_usd": trading_fee,
            "network_fee_usd": network_fee,
            "net_proceeds_usd": net_proceeds,
            "realized_pnl_usd": pnl,
            "slippage_pct": slippage,
            "filled_at": now.isoformat(),
            "mode": self.MODE,
            "cycle_id": cycle_id,
            "originating_cycle_id": position.get("cycle_id"),
        }

        self.orders[order_id] = order
        self.trades.append(deepcopy(order))

        result = {
            "status": "FILLED",
            "mode": self.MODE,
            "live_execution_enabled": False,
            "order": deepcopy(order),
            "position": deepcopy(position),
            "cash_balance_usd": round(
                self.cash_balance_usd, 8
            ),
        }

        self.idempotency_records[key] = {
            "fingerprint": fingerprint,
            "result": deepcopy(result),
        }

        return result

    def get_portfolio(self) -> dict:
        open_positions = [
            deepcopy(position)
            for position in self.positions.values()
            if position["status"] == "OPEN"
        ]

        return {
            "mode": self.MODE,
            "live_execution_enabled": False,
            "starting_balance_usd": self.starting_balance_usd,
            "cash_balance_usd": round(
                self.cash_balance_usd, 8
            ),
            "open_positions": open_positions,
            "open_position_count": len(open_positions),
            "completed_trade_count": sum(
                1 for trade in self.trades
                if trade["side"] == "SELL"
            ),
            "order_count": len(self.orders),
            "baseline_adjustments": deepcopy(self.baseline_adjustments),
            "baseline_adjustment_count": len(self.baseline_adjustments),
            "net_baseline_adjustment_usd": round(
                sum(
                    item.get("delta_usd", 0.0)
                    for item in self.baseline_adjustments
                    if isinstance(item, dict)
                ),
                8,
            ),
        }

    def get_trade_history(self) -> list[dict]:
        return deepcopy(self.trades)

    def set_position_exit_plan(
        self,
        position_id: str,
        exit_plan: dict,
        strategy_id: str | None = None,
    ) -> dict:
        plan = self._require_dict(exit_plan, "Exit plan")

        stop_loss = self._number(
            plan.get("stop_loss_pct"), "exit_plan.stop_loss_pct"
        )
        take_profit = self._number(
            plan.get("take_profit_pct"), "exit_plan.take_profit_pct"
        )
        maximum_holding = self._number(
            plan.get("maximum_holding_minutes"),
            "exit_plan.maximum_holding_minutes",
        )

        if not 0 < stop_loss < 100:
            raise TradeExecutorError("Stop loss must be between 0 and 100 percent.")

        if take_profit <= 0 or maximum_holding <= 0:
            raise TradeExecutorError(
                "Take profit and maximum holding time must be positive."
            )

        position = self.positions.get(position_id)
        if position is None or position.get("status") != "OPEN":
            raise TradeExecutorError("Cannot attach an exit plan to this position.")

        position["exit_plan"] = {
            "stop_loss_pct": stop_loss,
            "take_profit_pct": take_profit,
            "maximum_holding_minutes": maximum_holding,
        }
        position["strategy_id"] = strategy_id
        return deepcopy(position)

    def export_state(self) -> dict:
        """Return a complete serializable snapshot of the paper account."""
        return {
            "version": 1,
            "mode": self.MODE,
            "starting_balance_usd": self.starting_balance_usd,
            "cash_balance_usd": self.cash_balance_usd,
            "positions": deepcopy(self.positions),
            "orders": deepcopy(self.orders),
            "trades": deepcopy(self.trades),
            "idempotency_records": deepcopy(self.idempotency_records),
            "baseline_adjustments": deepcopy(self.baseline_adjustments),
        }

    def restore_state(self, state: dict) -> None:
        """Restore a previously persisted paper account."""
        state = self._require_dict(state, "Executor state")

        if state.get("version") != 1 or state.get("mode") != self.MODE:
            raise TradeExecutorError("Unsupported or invalid executor state.")

        starting_balance = self._number(
            state.get("starting_balance_usd"), "starting_balance_usd"
        )
        cash_balance = self._number(
            state.get("cash_balance_usd"), "cash_balance_usd"
        )

        if starting_balance <= 0 or cash_balance < 0:
            raise TradeExecutorError("Persisted account balances are invalid.")

        positions = state.get("positions")
        orders = state.get("orders")
        trades = state.get("trades")
        idempotency_records = state.get("idempotency_records")
        baseline_adjustments = state.get("baseline_adjustments", [])

        if not all(isinstance(item, dict) for item in (
            positions, orders, idempotency_records
        )) or not isinstance(trades, list) or not isinstance(baseline_adjustments, list):
            raise TradeExecutorError("Persisted account records are invalid.")

        for adjustment in baseline_adjustments:
            if not isinstance(adjustment, dict):
                raise TradeExecutorError("Invalid persisted baseline adjustment record.")
            self._number(
                adjustment.get("previous_starting_balance_usd"),
                "baseline_adjustment.previous_starting_balance_usd",
            )
            self._number(
                adjustment.get("new_starting_balance_usd"),
                "baseline_adjustment.new_starting_balance_usd",
            )
            self._number(
                adjustment.get("delta_usd"),
                "baseline_adjustment.delta_usd",
            )

        restored_idempotency = {}
        for key, record in idempotency_records.items():
            if not isinstance(record, dict):
                raise TradeExecutorError("Invalid persisted idempotency record.")
            fingerprint = record.get("fingerprint")
            if not isinstance(fingerprint, (tuple, list)):
                raise TradeExecutorError("Invalid persisted fingerprint.")
            if not isinstance(record.get("result"), dict):
                raise TradeExecutorError("Invalid persisted idempotency result.")

            restored_idempotency[key] = {
                "fingerprint": tuple(fingerprint),
                "result": deepcopy(record["result"]),
            }

        self.starting_balance_usd = starting_balance
        self.cash_balance_usd = cash_balance
        self.positions = deepcopy(positions)
        self.orders = deepcopy(orders)
        self.trades = deepcopy(trades)
        self.idempotency_records = restored_idempotency
        self.baseline_adjustments = deepcopy(baseline_adjustments)
