"""Persistent paper portfolio accounting and position management."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from agents.trade_executor import PaperTradeExecutor


class PortfolioManagerError(Exception):
    """Raised when portfolio management or persistence fails."""


def _report_json_default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Unsupported cycle report value: {type(value).__name__}")


class PortfolioManager:
    def __init__(
        self,
        executor: PaperTradeExecutor,
        database_path: str = "data/nexus_paper_trading.sqlite3",
        max_quote_age_seconds: float = 15.0,
    ):
        if not isinstance(executor, PaperTradeExecutor):
            raise PortfolioManagerError("A PaperTradeExecutor is required.")

        if (
            isinstance(max_quote_age_seconds, bool)
            or not isinstance(max_quote_age_seconds, (int, float))
            or max_quote_age_seconds <= 0
        ):
            raise PortfolioManagerError("Invalid maximum quote age.")

        self.executor = executor
        self.database_path = str(database_path)
        self.max_quote_age_seconds = float(max_quote_age_seconds)
        self.daily_baselines = {}

        database = Path(self.database_path)
        database.parent.mkdir(parents=True, exist_ok=True)
        self._secure_database_file(database)
        self._initialize_database()
        self._restore()

    @staticmethod
    def _secure_database_file(path: Path) -> None:
        """Keep persisted paper balances and trades private and reject symlinks."""
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags, 0o600)
        except OSError as exc:
            raise PortfolioManagerError(
                "Paper database must be a regular file with safe permissions."
            ) from exc
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise PortfolioManagerError("Paper database path must be a regular file.")
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)

    def _connect(self):
        return sqlite3.connect(self.database_path, timeout=10)

    def _initialize_database(self):
        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS paper_account (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS cycle_reports (
                    cycle_id TEXT PRIMARY KEY,
                    cycle_type TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    report_json TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS paper_cycle_idempotency (
                    key_digest TEXT PRIMARY KEY,
                    cycle_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                )
            """)

    @staticmethod
    def _idempotency_digest(key: str) -> str:
        if not isinstance(key, str) or not 16 <= len(key) <= 128:
            raise PortfolioManagerError("A cycle idempotency key of 16 to 128 characters is required.")
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    def get_cycle_id_for_idempotency_key(self, key: str) -> str | None:
        digest = self._idempotency_digest(key)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT cycle_id FROM paper_cycle_idempotency WHERE key_digest = ?",
                (digest,),
            ).fetchone()
        return row[0] if row else None

    def reserve_cycle_idempotency_key(self, key: str, cycle_id: str) -> None:
        digest = self._idempotency_digest(key)
        if not isinstance(cycle_id, str) or not cycle_id.strip():
            raise PortfolioManagerError("A cycle ID is required for idempotency reservation.")
        try:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO paper_cycle_idempotency VALUES (?, ?, ?)",
                    (digest, cycle_id.strip(), datetime.now(timezone.utc).isoformat()),
                )
        except sqlite3.IntegrityError as exc:
            raise PortfolioManagerError("Cycle idempotency key is already reserved.") from exc

    def save_cycle_report(self, report: dict) -> None:
        """Persist a completed intelligence or paper cycle report."""
        if not isinstance(report, dict):
            raise PortfolioManagerError("A cycle report is required.")
        cycle_id = report.get("cycle_id")
        cycle_type = report.get("cycle_type")
        started_at = report.get("started_at")
        finished_at = report.get("finished_at")
        if not all(isinstance(value, str) and value for value in (
            cycle_id, cycle_type, started_at, finished_at,
        )):
            raise PortfolioManagerError("Cycle report identity or timestamps are missing.")
        if cycle_type not in {"intelligence_only", "paper_trading"}:
            raise PortfolioManagerError("Unsupported cycle report type.")
        try:
            encoded = json.dumps(
                report, allow_nan=False, separators=(",", ":"),
                default=_report_json_default,
            )
        except (TypeError, ValueError) as exc:
            raise PortfolioManagerError("Cycle report is not valid JSON data.") from exc
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO cycle_reports
                   (cycle_id, cycle_type, started_at, finished_at, report_json)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(cycle_id) DO UPDATE SET
                     cycle_type=excluded.cycle_type,
                     started_at=excluded.started_at,
                     finished_at=excluded.finished_at,
                     report_json=excluded.report_json""",
                (cycle_id, cycle_type, started_at, finished_at, encoded),
            )
            connection.execute(
                """DELETE FROM cycle_reports WHERE cycle_id IN (
                     SELECT cycle_id FROM cycle_reports WHERE cycle_type = ?
                     ORDER BY finished_at DESC LIMIT -1 OFFSET 100
                   )""",
                (cycle_type,),
            )

    def get_latest_cycle_report(self, cycle_type: str) -> dict | None:
        if cycle_type not in {"intelligence_only", "paper_trading"}:
            raise PortfolioManagerError("Unsupported cycle report type.")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT report_json FROM cycle_reports WHERE cycle_type = ? "
                "ORDER BY finished_at DESC LIMIT 1",
                (cycle_type,),
            ).fetchone()
        if row is None:
            return None
        try:
            report = json.loads(row[0])
        except (TypeError, ValueError) as exc:
            raise PortfolioManagerError("Stored cycle report is malformed.") from exc
        if not isinstance(report, dict):
            raise PortfolioManagerError("Stored cycle report is malformed.")
        return report

    def get_cycle_report(self, cycle_id: str) -> dict | None:
        if not isinstance(cycle_id, str) or not cycle_id.strip():
            raise PortfolioManagerError("A cycle ID is required.")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT report_json FROM cycle_reports WHERE cycle_id = ?",
                (cycle_id.strip(),),
            ).fetchone()
        if row is None:
            return None
        try:
            report = json.loads(row[0])
        except (TypeError, ValueError) as exc:
            raise PortfolioManagerError("Stored cycle report is malformed.") from exc
        if not isinstance(report, dict):
            raise PortfolioManagerError("Stored cycle report is malformed.")
        return report

    def get_cycle_reports(self, *, cycle_type: str | None = None, limit: int = 100) -> list[dict]:
        if cycle_type is not None and cycle_type not in {"intelligence_only", "paper_trading"}:
            raise PortfolioManagerError("Unsupported cycle report type.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise PortfolioManagerError("Cycle report limit must be from 1 to 100.")
        with self._connect() as connection:
            if cycle_type is None:
                rows = connection.execute(
                    "SELECT report_json FROM cycle_reports ORDER BY finished_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT report_json FROM cycle_reports WHERE cycle_type = ? "
                    "ORDER BY finished_at DESC LIMIT ?",
                    (cycle_type, limit),
                ).fetchall()
        try:
            reports = [json.loads(row[0]) for row in rows]
        except (TypeError, ValueError) as exc:
            raise PortfolioManagerError("Stored cycle history is malformed.") from exc
        if any(not isinstance(report, dict) for report in reports):
            raise PortfolioManagerError("Stored cycle history is malformed.")
        return reports

    @staticmethod
    def _now(value=None):
        value = value or datetime.now(timezone.utc)
        if (
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() is None
        ):
            raise PortfolioManagerError("A timezone-aware timestamp is required.")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _parse_time(value, field):
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise PortfolioManagerError(
                    f"Invalid timestamp: {field}"
                ) from exc

        if (
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() is None
        ):
            raise PortfolioManagerError(
                f"Missing or timezone-naive timestamp: {field}"
            )

        return value.astimezone(timezone.utc)

    @staticmethod
    def _positive_number(value, field):
        if isinstance(value, bool):
            raise PortfolioManagerError(f"Invalid numeric value: {field}")
        try:
            result = float(value)
        except (TypeError, ValueError) as exc:
            raise PortfolioManagerError(
                f"Invalid numeric value: {field}"
            ) from exc

        if result <= 0 or result != result or result == float("inf"):
            raise PortfolioManagerError(f"Invalid numeric value: {field}")
        return result

    def _snapshot(self):
        return {
            "executor": self.executor.export_state(),
            "daily_baselines": deepcopy(self.daily_baselines),
        }

    def _persist(self):
        state_json = json.dumps(
            self._snapshot(),
            allow_nan=False,
            separators=(",", ":"),
        )
        updated_at = datetime.now(timezone.utc).isoformat()

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO paper_account (id, state_json, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (state_json, updated_at),
            )

    def _restore(self):
        # Keep the boot-time configuration before restoring the persisted account.
        # Empty accounts may follow a changed configured baseline; active accounts
        # retain their persisted values until an owner explicitly adjusts them.
        configured_starting_balance = self.executor.starting_balance_usd
        with self._connect() as connection:
            row = connection.execute(
                "SELECT state_json FROM paper_account WHERE id = 1"
            ).fetchone()

        if row is None:
            self._persist()
            return

        try:
            state = json.loads(row[0])
            if not isinstance(state, dict):
                raise ValueError("Account state is not an object.")

            self.executor.restore_state(state["executor"])
            baselines = state.get("daily_baselines", {})
            if not isinstance(baselines, dict):
                raise ValueError("Invalid daily baselines.")
            self.daily_baselines = baselines
        except Exception as exc:
            raise PortfolioManagerError(
                "Could not restore persisted paper account. "
                "The database was left unchanged."
            ) from exc

        if not self._has_financial_activity():
            self._reconcile_baseline(configured_starting_balance, automatic_empty=True)

    def _has_financial_activity(self) -> bool:
        return bool(
            self.executor.positions
            or self.executor.orders
            or self.executor.trades
            or self.executor.idempotency_records
            or abs(self.executor.cash_balance_usd - self.executor.starting_balance_usd) > 1e-9
        )

    def _reconcile_baseline(self, target: float, *, automatic_empty: bool) -> dict | None:
        before = self._snapshot()
        try:
            adjustment = self.executor.reconcile_starting_balance(target)
            if adjustment is None:
                return None
            if automatic_empty and adjustment["adjustment_type"] != "EMPTY_ACCOUNT_RECONCILIATION":
                raise PortfolioManagerError("Automatic baseline reconciliation is limited to empty accounts.")
            # Keep today's already-established daily P&L invariant when cash changes
            # solely because the account baseline was explicitly adjusted.
            today = datetime.now(timezone.utc).date().isoformat()
            if today in self.daily_baselines:
                self.daily_baselines[today] += adjustment["delta_usd"]
            self._persist()
            return adjustment
        except Exception:
            self.executor.restore_state(before["executor"])
            self.daily_baselines = before["daily_baselines"]
            raise

    def adjust_configured_starting_balance(self, target: float) -> dict | None:
        """Apply the configured balance to an active paper account with an audit record."""
        return self._reconcile_baseline(target, automatic_empty=False)

    def open_position(
        self,
        risk_approval: dict,
        execution_quote: dict,
        idempotency_key: str,
        exit_plan: dict,
        strategy_id: str | None = None,
        now: datetime | None = None,
        cycle_id: str | None = None,
    ) -> dict:
        """Open through the executor, attach exit rules, then persist atomically."""
        if not isinstance(exit_plan, dict):
            raise PortfolioManagerError("A strategy exit plan is required.")

        # Validate the exit plan before money/account state is changed.
        stop = self._positive_number(
            exit_plan.get("stop_loss_pct"), "stop_loss_pct"
        )
        target = self._positive_number(
            exit_plan.get("take_profit_pct"), "take_profit_pct"
        )
        holding = self._positive_number(
            exit_plan.get("maximum_holding_minutes"),
            "maximum_holding_minutes",
        )
        if stop >= 100:
            raise PortfolioManagerError("Stop loss must be below 100 percent.")

        before = self._snapshot()
        try:
            result = self.executor.execute_entry(
                risk_approval=risk_approval,
                market_snapshot=execution_quote,
                idempotency_key=idempotency_key,
                now=now,
                cycle_id=cycle_id,
            )
            position_id = result["position"]["position_id"]

            self.executor.set_position_exit_plan(
                position_id,
                {
                    "stop_loss_pct": stop,
                    "take_profit_pct": target,
                    "maximum_holding_minutes": holding,
                },
                strategy_id=strategy_id,
            )
            self._persist()
            result["position"] = self.executor.positions[position_id].copy()
            return result
        except Exception:
            self.executor.restore_state(before["executor"])
            self.daily_baselines = before["daily_baselines"]
            raise

    def _validate_market_quote(self, position, quote, now):
        if not isinstance(quote, dict):
            raise PortfolioManagerError("Market quote is not an object.")

        if quote.get("chain") != position.get("chain"):
            raise PortfolioManagerError("Market quote chain does not match position.")

        if quote.get("token_address") != position.get("token_address"):
            raise PortfolioManagerError("Market quote token does not match position.")

        observed_at = self._parse_time(
            quote.get("observed_at"), "quote.observed_at"
        )
        age = (now - observed_at).total_seconds()

        if age < 0:
            raise PortfolioManagerError("Market quote timestamp is in the future.")
        if age > self.max_quote_age_seconds:
            raise PortfolioManagerError("Market quote is stale.")

        price = self._positive_number(quote.get("price_usd"), "price_usd")

        if quote.get("token_decimals") != position.get("token_decimals"):
            raise PortfolioManagerError("Market quote token decimals do not match.")

        return price

    @staticmethod
    def _exit_reason(position, price, now):
        plan = position.get("exit_plan")
        if not isinstance(plan, dict):
            return "BLOCKED: position has no stored exit plan"

        entry = position["entry_price_usd"]
        stop_price = entry * (1 - plan["stop_loss_pct"] / 100)
        target_price = entry * (1 + plan["take_profit_pct"] / 100)

        if price <= stop_price:
            return "STOP_LOSS"

        if price >= target_price:
            return "TAKE_PROFIT"

        opened_at = PortfolioManager._parse_time(
            position["opened_at"], "position.opened_at"
        )
        elapsed = (now - opened_at).total_seconds() / 60

        if elapsed < 0:
            return "BLOCKED: position opening time is in the future"

        if elapsed >= plan["maximum_holding_minutes"]:
            return "MAX_HOLDING_TIME"

        return None

    @staticmethod
    def _close_key(position_id, reason):
        raw = f"{position_id}:{reason}:paper-exit"
        return hashlib.sha256(raw.encode()).hexdigest()

    def monitor_positions(
        self,
        market_quote_provider,
        now: datetime | None = None,
        cycle_id: str | None = None,
    ) -> dict:
        """
        Check open positions and close triggered exits.

        The provider must return a fresh executor-compatible quote for each
        position. No quote or stale quote means no close.
        """
        supplied_now = now is not None
        now = self._now(now)
        report = {
            "checked": 0,
            "closed": 0,
            "positions": [],
            "mode": "paper",
            "live_execution_enabled": False,
        }

        if not callable(market_quote_provider):
            raise PortfolioManagerError("A market quote provider is required.")

        open_positions = self.executor.get_portfolio()["open_positions"]

        for position in open_positions:
            report["checked"] += 1
            item = {"position_id": position["position_id"]}

            try:
                quote = market_quote_provider(position)
                quote_now = now if supplied_now else self._now()
                price = self._validate_market_quote(position, quote, quote_now)
                reason = self._exit_reason(position, price, quote_now)

                if reason is None:
                    item.update({
                        "status": "HOLD",
                        "market_price_usd": price,
                    })
                    report["positions"].append(item)
                    continue

                if reason.startswith("BLOCKED:"):
                    item.update({"status": "BLOCKED", "reason": reason})
                    report["positions"].append(item)
                    continue

                before = self._snapshot()
                try:
                    close_result = self.executor.close_position(
                        position_id=position["position_id"],
                        market_snapshot=quote,
                        idempotency_key=self._close_key(
                            position["position_id"], reason
                        ),
                        now=quote_now,
                        cycle_id=cycle_id,
                    )
                    self.executor.positions[position["position_id"]][
                        "exit_reason"
                    ] = reason
                    self._persist()
                except Exception:
                    self.executor.restore_state(before["executor"])
                    self.daily_baselines = before["daily_baselines"]
                    raise

                item.update({
                    "status": "CLOSED",
                    "reason": reason,
                    "execution": close_result,
                })
                report["closed"] += 1

            except Exception as exc:
                item.update({
                    "status": "BLOCKED",
                    "reason": str(exc),
                })

            report["positions"].append(item)

        return report

    def get_portfolio(
        self,
        market_quote_provider=None,
        now: datetime | None = None,
    ) -> dict:
        """Return cash and marked-to-market metrics without inventing prices."""
        supplied_now = now is not None
        now = self._now(now)
        base = self.executor.get_portfolio()
        open_positions = base["open_positions"]

        market_values = {}
        unrealized_pnl = {}
        valuation_errors = []
        successful_quote_times = []

        for position in open_positions:
            position_id = position["position_id"]

            if not callable(market_quote_provider):
                valuation_errors.append({
                    "position_id": position_id,
                    "reason": "No market quote provider configured.",
                })
                continue

            try:
                quote = market_quote_provider(position)
                quote_now = now if supplied_now else self._now()
                price = self._validate_market_quote(position, quote, quote_now)
                retrieved_at = quote.get("retrieved_at") if isinstance(quote, dict) else None
                if isinstance(retrieved_at, str):
                    successful_quote_times.append(
                        self._parse_time(retrieved_at, "quote.retrieved_at").isoformat()
                    )
                value = position["quantity"] * price

                market_values[position_id] = value
                unrealized_pnl[position_id] = (
                    value - position["total_entry_cost_usd"]
                )
            except Exception as exc:
                valuation_errors.append({
                    "position_id": position_id,
                    "reason": str(exc),
                })

        complete = len(valuation_errors) == 0
        cash = base["cash_balance_usd"]
        total_exposure = sum(market_values.values())

        total_equity = cash + total_exposure if complete else None
        total_unrealized = sum(unrealized_pnl.values()) if complete else None

        daily_pnl = None
        if complete:
            date_key = now.date().isoformat()
            if date_key not in self.daily_baselines:
                self.daily_baselines[date_key] = total_equity
                self._persist()

            daily_pnl = total_equity - self.daily_baselines[date_key]

        return {
            **base,
            "available_balance_usd": cash,
            "equity_usd": total_equity,
            "current_exposure_usd": total_exposure if complete else None,
            "unrealized_pnl_usd": total_unrealized,
            "daily_pnl_usd": daily_pnl,
            "valuation_complete": complete,
            "valuation_errors": valuation_errors,
            "position_market_values_usd": market_values,
            "position_unrealized_pnl_usd": unrealized_pnl,
            "latest_quote_retrieved_at": max(successful_quote_times) if successful_quote_times else None,
        }
