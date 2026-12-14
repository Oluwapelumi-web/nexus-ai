"""Central orchestration for the NEXUS AI trading pipeline."""

from __future__ import annotations

import hashlib
import logging
import math
import threading
import uuid
from copy import deepcopy
from datetime import datetime, timezone

from agents.token_discovery import TokenDiscoveryAgent
from agents.market_analyst import MarketAnalystAgent
from agents.strategy_lab import StrategyLab
from agents.risk_command import RiskCommand
from agents.trade_executor import PaperTradeExecutor
from agents.portfolio_manager import PortfolioManager
from agents.performance_auditor import PerformanceAuditor
from agents.token_safety_inspector import TokenSafetyInspector

logger = logging.getLogger(__name__)


class CentralEngine:
    """Coordinates discovery, analysis, risk and paper portfolio operations."""

    def __init__(
        self,
        discovery=None,
        analyst=None,
        strategy=None,
        safety_inspector=None,
        risk_command=None,
        executor=None,
        auditor=None,
        portfolio_manager=None,
    ):
        self.discovery = discovery or TokenDiscoveryAgent()
        self.analyst = analyst or MarketAnalystAgent()
        self.strategy = strategy or StrategyLab()
        self.safety_inspector = safety_inspector or TokenSafetyInspector()
        self.risk_command = risk_command or RiskCommand()

        if portfolio_manager is not None:
            if not isinstance(portfolio_manager, PortfolioManager):
                raise TypeError("A valid PortfolioManager is required.")

            if executor is not None and executor is not portfolio_manager.executor:
                raise ValueError(
                    "CentralEngine and PortfolioManager must share "
                    "the exact same executor instance."
                )

            self.portfolio_manager = portfolio_manager
            self.executor = portfolio_manager.executor
        else:
            self.portfolio_manager = None
            self.executor = executor or PaperTradeExecutor()

        self.auditor = auditor or PerformanceAuditor()
        # Retain only the latest completed report for read-only observability.
        # API reads this value; they never start a cycle themselves.
        self.last_report = None
        self.last_intelligence_report = None
        self._active_intelligence_report = None
        self._intelligence_cycle_lock = threading.Lock()
        self._intelligence_state_lock = threading.RLock()
        self._intelligence_progress = {
            "status": "NOT_YET_RUN",
            "cycle_id": None,
            "stage": None,
            "started_at": None,
            "finished_at": None,
            "processed_count": 0,
            "total_candidates": 0,
            "current_token": None,
            "reason": "No controlled Solana intelligence cycle has run.",
        }
        self.agent_activity = self._initial_agent_activity()
        if self.portfolio_manager is not None:
            try:
                self.last_report = self.portfolio_manager.get_latest_cycle_report(
                    "paper_trading"
                )
                self.last_intelligence_report = self.portfolio_manager.get_latest_cycle_report(
                    "intelligence_only"
                )
                restored_activity = (
                    self.last_intelligence_report.get("agent_activity")
                    if isinstance(self.last_intelligence_report, dict) else None
                )
                if isinstance(restored_activity, dict):
                    self.agent_activity.update(deepcopy(restored_activity))
            except Exception:
                logger.exception("Persisted cycle reports could not be restored")

    def _initial_agent_activity(self):
        configured = {
            "token_discovery": (self.discovery, "discover"),
            "market_analyst": (self.analyst, "analyze"),
            "token_safety_inspector": (self.safety_inspector, "inspect"),
            "strategy_lab": (self.strategy, "evaluate_token"),
            "risk_command": (self.risk_command, "evaluate"),
            "trade_executor": (self.executor, "execute_entry"),
        }
        result = {}
        for name, (agent, method) in configured.items():
            ready = callable(getattr(agent, method, None))
            result[name] = {
                "agent": name,
                "state": "BLOCKED" if name == "trade_executor" else (
                    "READY" if ready else "NOT_CONFIGURED"
                ),
                "last_execution_at": None,
                "cycle_id": None,
                "result": None,
                "reason": (
                    "Execution is disabled for intelligence-only cycles."
                    if name == "trade_executor" else
                    "Configured; no intelligence-cycle execution has run."
                    if ready else "Required callable is not configured."
                ),
            }
        return result

    def get_agent_activity(self):
        with self._intelligence_state_lock:
            return deepcopy(self.agent_activity)

    def get_intelligence_progress(self):
        with self._intelligence_state_lock:
            return deepcopy(self._intelligence_progress)

    def get_intelligence_report(self):
        with self._intelligence_state_lock:
            report = self.last_intelligence_report
            return deepcopy(report) if isinstance(report, dict) else None

    def _set_intelligence_progress(self, **values):
        with self._intelligence_state_lock:
            self._intelligence_progress.update(values)

    def queue_intelligence_cycle(self, cycle_id):
        queued_at = datetime.now(timezone.utc).isoformat()
        self._set_intelligence_progress(
            status="QUEUED", cycle_id=cycle_id, stage="queued",
            started_at=queued_at, finished_at=None, processed_count=0,
            total_candidates=0, current_token=None, reason=None,
        )

    def _set_agent_activity(
        self, name, state, *, cycle_id, result=None, reason=None,
        last_execution_at=None,
    ):
        with self._intelligence_state_lock:
            current = self.agent_activity[name]
            current.update({
                "state": state,
                "cycle_id": cycle_id,
                "result": result,
                "reason": reason,
            })
            if last_execution_at is not None:
                current["last_execution_at"] = last_execution_at

    @staticmethod
    def _intelligence_error(stage, exc):
        # Provider exceptions can contain credential-bearing request URLs.
        # Retain the failure class and stage without copying exception text.
        return {
            "stage": stage,
            "error": f"{stage.replace('_', ' ').capitalize()} failed ({type(exc).__name__}).",
        }

    @staticmethod
    def _group_intelligence_discoveries(records):
        grouped = {}
        invalid = []
        for record in records:
            if not isinstance(record, dict):
                invalid.append({
                    "token_address": None,
                    "status": "BLOCKED",
                    "blocked_at": "discovery",
                    "reason": "Discovery returned a malformed token record.",
                    "stages": {},
                })
                continue
            address = record.get("token_address")
            if not isinstance(address, str) or not address.strip():
                invalid.append({
                    "token_address": None,
                    "status": "BLOCKED",
                    "blocked_at": "discovery",
                    "reason": "Discovery record has no token address.",
                    "stages": {},
                })
                continue
            address = address.strip()
            if address not in grouped:
                grouped[address] = {
                    **deepcopy(record),
                    "token_address": address,
                    "pool_inventory": None,
                }
            aggregate = grouped[address]
            inventory = record.get("pool_inventory")
            if inventory is None:
                continue
            if not isinstance(inventory, dict) or not isinstance(inventory.get("pools"), list):
                aggregate["_pool_inventory_error"] = "Pool inventory is malformed."
                continue
            current = aggregate["pool_inventory"]
            if current is None:
                current = {
                    "source": inventory.get("source", "DexScreener"),
                    "coverage": inventory.get(
                        "coverage", "dexscreener_indexed_pools_only"
                    ),
                    "coverage_complete": False,
                    "token_address": address,
                    "pools": [],
                }
                aggregate["pool_inventory"] = current
            known = {
                pool.get("pair_address") for pool in current["pools"]
                if isinstance(pool, dict)
            }
            for pool in inventory["pools"]:
                pair_address = pool.get("pair_address") if isinstance(pool, dict) else None
                if pair_address is None or pair_address not in known:
                    current["pools"].append(deepcopy(pool))
                    if pair_address is not None:
                        known.add(pair_address)
        return grouped, invalid

    def run_intelligence_cycle(self, *, now=None, cycle_id=None):
        """Run discovery, market analysis and safety only; never runs trading stages."""
        if not self._intelligence_cycle_lock.acquire(blocking=False):
            progress = self.get_intelligence_progress()
            return {
                "status": "BLOCKED",
                "cycle_id": progress.get("cycle_id"),
                "reason": "Another intelligence cycle is already running.",
            }
        try:
            return self._run_intelligence_cycle_locked(now=now, cycle_id=cycle_id)
        except Exception as exc:
            with self._intelligence_state_lock:
                report = self._active_intelligence_report
            if isinstance(report, dict):
                report["errors"].append(self._intelligence_error("intelligence_cycle", exc))
                report["status"] = "ERROR"
                return self._complete_intelligence_cycle(report)
            raise
        finally:
            if self._intelligence_cycle_lock.locked():
                self._intelligence_cycle_lock.release()

    def _run_intelligence_cycle_locked(self, *, now=None, cycle_id=None):
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Cycle timestamp must be timezone-aware.")
        cycle_id = cycle_id or str(uuid.uuid4())
        started_at = now.isoformat()
        report = {
            "cycle_id": cycle_id,
            "cycle_type": "intelligence_only",
            "mode": "intelligence_only",
            "started_at": started_at,
            "finished_at": None,
            "status": "RUNNING",
            "coverage": "dexscreener_indexed_pools_only",
            "coverage_complete": False,
            "discovery_scope": None,
            "discovered_count": 0,
            "candidate_count": 0,
            "processed_count": 0,
            "analysed_count": 0,
            "safety_inspected_count": 0,
            "blocked_count": 0,
            "errors": [],
            "results": [],
            "trading_executed": False,
        }
        with self._intelligence_state_lock:
            self._active_intelligence_report = report
            self._intelligence_progress = {
                "status": "RUNNING", "cycle_id": cycle_id,
                "stage": "discovery", "started_at": started_at,
                "finished_at": None, "processed_count": 0,
                "total_candidates": 0, "current_token": None,
                "reason": None,
            }

        invoked_at = datetime.now(timezone.utc).isoformat()
        try:
            discover = getattr(self.discovery, "discover", None)
            if not callable(discover):
                self._set_agent_activity(
                    "token_discovery", "NOT_CONFIGURED", cycle_id=cycle_id,
                    result=None, reason="Discovery callable is not configured.",
                )
                raise RuntimeError("Token discovery is not configured.")
            self._set_agent_activity(
                "token_discovery", "RUNNING", cycle_id=cycle_id,
                result=None, reason="Requesting DexScreener-indexed Solana pools.",
                last_execution_at=invoked_at,
            )
            if hasattr(self.discovery, "last_discovery_scope"):
                self.discovery.last_discovery_scope = None
            records = discover()
            if not isinstance(records, list):
                raise TypeError("Discovery must return a list.")
            grouped, invalid = self._group_intelligence_discoveries(records)
            report["discovered_count"] = len(records)
            report["candidate_count"] = len(grouped)
            scopes = [
                record.get("discovery_scope") for record in grouped.values()
                if isinstance(record.get("discovery_scope"), dict)
            ]
            agent_scope = getattr(self.discovery, "last_discovery_scope", None)
            if isinstance(agent_scope, dict):
                report["discovery_scope"] = deepcopy(agent_scope)
            elif scopes:
                report["discovery_scope"] = deepcopy(scopes[0])
            report["results"].extend(invalid)
            report["blocked_count"] += len(invalid)
            self._set_agent_activity(
                "token_discovery", "COMPLETED", cycle_id=cycle_id,
                result={"records": len(records), "unique_tokens": len(grouped)},
                reason="DexScreener provider response was normalized; coverage remains indexed-only.",
            )
            self._set_intelligence_progress(
                stage="market_analysis", total_candidates=len(grouped),
                current_token=None,
            )
        except Exception as exc:
            if callable(getattr(self.discovery, "discover", None)):
                self._set_agent_activity(
                    "token_discovery", "ERROR", cycle_id=cycle_id,
                    result=None, reason=f"Discovery failed ({type(exc).__name__}).",
                )
            report["errors"].append(self._intelligence_error("discovery", exc))
            report["status"] = "ERROR"
            return self._complete_intelligence_cycle(report)

        if invalid:
            self._set_agent_activity(
                "token_discovery", "COMPLETED", cycle_id=cycle_id,
                result={"records": len(records), "malformed_records": len(invalid)},
                reason="Provider response completed with malformed discovery records blocked.",
            )

        for address, discovered in grouped.items():
            result = {
                "token_address": address,
                "status": "RUNNING",
                "discovery_record": deepcopy(discovered),
                "stages": {
                    "discovery": {
                        "status": "COMPLETED",
                        "provider": "DexScreener",
                        "received_at": max((
                            pool.get("received_at") for pool in
                            (discovered.get("pool_inventory") or {}).get("pools", [])
                            if isinstance(pool, dict) and isinstance(pool.get("received_at"), str)
                        ), default=None),
                        "pool_inventory": deepcopy(discovered.get("pool_inventory")),
                    },
                },
            }
            self._set_intelligence_progress(
                stage="market_analysis", current_token=address,
            )
            market_ok = False
            market_data = None
            try:
                self._set_agent_activity(
                    "market_analyst", "RUNNING", cycle_id=cycle_id,
                    result=None, reason=f"Analyzing available market data for {address}.",
                    last_execution_at=datetime.now(timezone.utc).isoformat(),
                )
                market_data = self._normalize_discovery_market_data(
                    address, discovered, now=now,
                )
                analysis = self.analyst.analyze(market_data)
                if not isinstance(analysis, dict):
                    raise TypeError("Market analyst returned malformed data.")
                result["stages"]["market_analysis"] = {
                    "status": "COMPLETED",
                    "provider": market_data.get("source", "unknown"),
                    "primary_pool": {
                        key: market_data.get(key) for key in (
                            "pair_address", "dex", "token_address", "token_symbol",
                            "token_side", "quote_address", "price_usd",
                            "liquidity_usd", "volume_24h_usd", "received_at",
                            "source_observed_at", "source_timestamp_available",
                        )
                    },
                    "analysis": analysis,
                }
                market_ok = True
                report["analysed_count"] += 1
                self._set_agent_activity(
                    "market_analyst", "COMPLETED", cycle_id=cycle_id,
                    result={"token_address": address, "status": "analysis_complete"},
                    reason="Market analysis completed using the selected DexScreener pool record.",
                )
            except Exception as exc:
                result["stages"]["market_analysis"] = {
                    "status": "BLOCKED", "reason": str(exc),
                }
                result["blocked_at"] = "market_analysis"
                result["reason"] = str(exc)
                report["blocked_count"] += 1
                self._set_agent_activity(
                    "market_analyst", "BLOCKED", cycle_id=cycle_id,
                    result={"token_address": address, "status": "BLOCKED"},
                    reason=f"Market data unavailable or invalid ({type(exc).__name__}).",
                )

            self._set_intelligence_progress(
                stage="token_safety_inspection", current_token=address,
            )
            safety_ok = False
            try:
                inspect = getattr(self.safety_inspector, "inspect", None)
                if not callable(inspect):
                    self._set_agent_activity(
                        "token_safety_inspector", "NOT_CONFIGURED", cycle_id=cycle_id,
                        result=None, reason="Safety inspection callable is not configured.",
                    )
                    raise RuntimeError("Safety inspection is not configured.")
                self._set_agent_activity(
                    "token_safety_inspector", "RUNNING", cycle_id=cycle_id,
                    result=None, reason=f"Inspecting available safety evidence for {address}.",
                    last_execution_at=datetime.now(timezone.utc).isoformat(),
                )
                safety = inspect(
                    address, pool_inventory=discovered.get("pool_inventory")
                )
                if not isinstance(safety, dict):
                    raise TypeError("Safety inspector returned malformed data.")
                result["stages"]["token_safety"] = safety
                safety_ok = True
                report["safety_inspected_count"] += 1
                self._set_agent_activity(
                    "token_safety_inspector", "COMPLETED", cycle_id=cycle_id,
                    result={"token_address": address, "status": safety.get("status", "UNKNOWN")},
                    reason="Safety inspection returned; individual checks retain PASS/FAIL/UNKNOWN.",
                )
            except Exception as exc:
                result["stages"]["token_safety"] = {
                    "status": "ERROR", "result": None,
                    "reason": f"Safety inspection failed ({type(exc).__name__}).",
                }
                result["blocked_at"] = result.get("blocked_at", "token_safety")
                result["reason"] = result.get(
                    "reason", f"Safety inspection failed ({type(exc).__name__})."
                )
                report["blocked_count"] += 1
                report["errors"].append(self._intelligence_error("token_safety", exc))
                if callable(getattr(self.safety_inspector, "inspect", None)):
                    self._set_agent_activity(
                        "token_safety_inspector", "ERROR", cycle_id=cycle_id,
                        result={"token_address": address, "status": "ERROR"},
                        reason=f"Safety inspection failed ({type(exc).__name__}).",
                    )

            result["status"] = "COMPLETED" if market_ok and safety_ok else "BLOCKED"
            report["results"].append(result)
            report["processed_count"] += 1
            self._set_intelligence_progress(
                processed_count=report["processed_count"], current_token=None,
            )

        report["status"] = "COMPLETED_WITH_ERRORS" if report["errors"] else "COMPLETED"
        return self._complete_intelligence_cycle(report)

    def _complete_intelligence_cycle(self, report):
        finished_at = datetime.now(timezone.utc).isoformat()
        report["finished_at"] = finished_at
        report["agent_activity"] = self.get_agent_activity()
        report["trading_executed"] = False
        self._persist_cycle_report(report)
        if report.get("errors"):
            report["status"] = "COMPLETED_WITH_ERRORS" if report["status"] == "COMPLETED" else report["status"]
        with self._intelligence_state_lock:
            self.last_intelligence_report = deepcopy(report)
            self._active_intelligence_report = None
            self._intelligence_progress.update({
                "status": report["status"],
                "cycle_id": report["cycle_id"],
                "stage": "complete",
                "finished_at": finished_at,
                "processed_count": report["processed_count"],
                "total_candidates": report["candidate_count"],
                "current_token": None,
                "reason": report.get("errors") or None,
            })
        return deepcopy(report)

    @staticmethod
    def _blocked(token_address, stage, reason):
        return {
            "token_address": token_address,
            "status": "BLOCKED",
            "blocked_at": stage,
            "reason": str(reason),
        }

    @staticmethod
    def _idempotency_key(cycle_id, token_address):
        value = f"{cycle_id}:{token_address}:paper-entry"
        return hashlib.sha256(value.encode()).hexdigest()

    @staticmethod
    def _market_number(value, field, *, nonnegative=False, positive=False):
        if isinstance(value, bool):
            raise ValueError(f"{field} must be a finite number.")
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field} is missing or invalid.") from exc
        if not math.isfinite(number):
            raise ValueError(f"{field} must be finite.")
        if positive and number <= 0:
            raise ValueError(f"{field} must be positive.")
        if nonnegative and number < 0:
            raise ValueError(f"{field} cannot be negative.")
        return number

    @classmethod
    def _normalize_discovery_market_data(cls, token_address, discovered, *, now=None):
        """Select and validate one pool for market analysis and strategy."""
        if discovered.get("_pool_inventory_error"):
            raise ValueError(discovered["_pool_inventory_error"])
        inventory = discovered.get("pool_inventory")
        if inventory is None:
            # Keep supporting discovery agents that already return a flat
            # market record, while validating it through the same contract.
            candidates = [(discovered, False)]
        elif not isinstance(inventory, dict):
            raise ValueError("Pool inventory is malformed.")
        else:
            pools = inventory.get("pools")
            if not isinstance(pools, list):
                raise ValueError("Pool inventory has no valid pools list.")
            if not pools:
                raise ValueError("Pool inventory contains no indexed pools.")
            candidates = [(pool, True) for pool in pools]

        valid = []
        invalid_reasons = []
        data_time = now or datetime.now(timezone.utc)
        optional_numeric_fields = (
            "price_change_1h_pct",
            "price_change_6h_pct",
            "price_change_24h_pct",
        )
        optional_count_fields = ("buys_1h", "sells_1h")

        for pool, from_inventory in candidates:
            try:
                if not isinstance(pool, dict):
                    raise ValueError("Pool record is malformed.")
                if pool.get("chain") != "solana":
                    raise ValueError("Pool chain is missing or unsupported.")
                if pool.get("token_address") != token_address:
                    raise ValueError("Pool token address does not match discovery.")
                symbol = pool.get("token_symbol")
                if not isinstance(symbol, str) or not symbol.strip():
                    raise ValueError("Pool token symbol is missing.")
                pair_address = pool.get("pair_address")
                if from_inventory and (
                    not isinstance(pair_address, str) or not pair_address.strip()
                ):
                    raise ValueError("Pool pair address is missing.")
                if from_inventory:
                    received_at = pool.get("received_at")
                    if not isinstance(received_at, str):
                        raise ValueError("Pool provider retrieval timestamp is missing.")
                    try:
                        received = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
                    except ValueError as exc:
                        raise ValueError("Pool provider retrieval timestamp is malformed.") from exc
                    if received.tzinfo is None or received.utcoffset() is None:
                        raise ValueError("Pool provider retrieval timestamp has no timezone.")
                    age = (data_time - received).total_seconds()
                    if age < -30 or age > 300:
                        raise ValueError("Pool provider retrieval data is stale or from the future.")

                price = cls._market_number(
                    pool.get("price_usd"), "price_usd", positive=True
                )
                liquidity = cls._market_number(
                    pool.get("liquidity_usd"),
                    "liquidity_usd",
                    nonnegative=True,
                )
                volume = cls._market_number(
                    pool.get("volume_24h_usd"),
                    "volume_24h_usd",
                    nonnegative=True,
                )

                normalized = dict(pool)
                normalized.update({
                    "chain": "solana",
                    "token_address": token_address,
                    "token_symbol": symbol.strip(),
                    "price_usd": price,
                    "liquidity_usd": liquidity,
                    "volume_24h_usd": volume,
                })

                for field in optional_numeric_fields:
                    value = pool.get(field)
                    if value is not None:
                        normalized[field] = cls._market_number(value, field)
                    else:
                        normalized[field] = None

                for field in optional_count_fields:
                    value = pool.get(field)
                    if value is None:
                        normalized[field] = None
                        continue
                    count = cls._market_number(
                        value, field, nonnegative=True
                    )
                    if not count.is_integer():
                        raise ValueError(f"{field} must be an integer.")
                    normalized[field] = int(count)

                # Greatest usable liquidity wins; pair address gives stable
                # selection when pools have equal liquidity.
                valid.append((
                    -liquidity,
                    pair_address if isinstance(pair_address, str) else "",
                    normalized,
                ))
            except ValueError as exc:
                invalid_reasons.append(str(exc))

        if not valid:
            detail = "; ".join(dict.fromkeys(invalid_reasons))
            raise ValueError(
                "No pool has complete valid market data"
                + (f": {detail}" if detail else ".")
            )

        valid.sort(key=lambda item: (item[0], item[1]))
        return valid[0][2]

    def run_cycle(
        self,
        *,
        portfolio=None,
        market_snapshot_provider=None,
        execution_quote_provider=None,
        portfolio_quote_provider=None,
        execute_paper=False,
        candidate_token_address=None,
        now=None,
        cycle_id=None,
    ):
        fixed_cycle_time = now is not None
        now = now or datetime.now(timezone.utc)

        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Cycle timestamp must be timezone-aware.")

        cycle_id = cycle_id or str(uuid.uuid4())

        report = {
            "cycle_id": cycle_id,
            "cycle_type": "paper_trading",
            "started_at": now.isoformat(),
            "mode": "paper",
            "live_execution_enabled": False,
            "paper_execution_requested": bool(execute_paper),
            "status": "RUNNING",
            "discovered_count": 0,
            "analysed_count": 0,
            "candidate_count": 0,
            "blocked_count": 0,
            "executed_count": 0,
            "results": [],
            "requested_token_address": candidate_token_address,
            "errors": [],
            "portfolio_management": None,
            "audit": None,
        }

        # Existing positions are monitored before considering new entries.
        portfolio_monitoring_failed = False

        if self.portfolio_manager is not None:
            try:
                existing = self.executor.get_portfolio()["open_positions"]

                if existing and callable(portfolio_quote_provider):
                    report["portfolio_management"] = (
                        self.portfolio_manager.monitor_positions(
                            market_quote_provider=portfolio_quote_provider,
                            now=now if fixed_cycle_time else None,
                            cycle_id=cycle_id,
                        )
                    )
                elif existing:
                    report["portfolio_management"] = {
                        "status": "NOT_RUN",
                        "reason": (
                            "No portfolio quote provider. "
                            "Existing positions were not monitored."
                        ),
                        "checked": 0,
                        "closed": 0,
                        "positions": [],
                    }
                else:
                    report["portfolio_management"] = {
                        "status": "NO_OPEN_POSITIONS",
                        "checked": 0,
                        "closed": 0,
                        "positions": [],
                    }

            except Exception as exc:
                logger.exception("Portfolio position monitoring failed")
                portfolio_monitoring_failed = True
                report["errors"].append({
                    "stage": "portfolio_monitoring",
                    "error": str(exc),
                })

        # Discovery
        try:
            tokens = self.discovery.discover()

            if not isinstance(tokens, list):
                raise TypeError("Discovery must return a list.")

            report["discovered_count"] = len(tokens)
            discovery_refreshes = []
            for item in tokens:
                inventory = item.get("pool_inventory") if isinstance(item, dict) else None
                pools = inventory.get("pools") if isinstance(inventory, dict) else None
                for pool in (pools if isinstance(pools, list) else []):
                    observed = pool.get("received_at") if isinstance(pool, dict) else None
                    if not isinstance(observed, str):
                        continue
                    try:
                        parsed = datetime.fromisoformat(observed.replace("Z", "+00:00"))
                    except ValueError:
                        continue
                    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
                        discovery_refreshes.append(parsed.astimezone(timezone.utc))
            if discovery_refreshes:
                report["last_successful_data_refresh_at"] = max(discovery_refreshes).isoformat()

        except Exception as exc:
            logger.exception("Token discovery failed")
            report["errors"].append({
                "stage": "discovery",
                "error": str(exc),
            })
            report["status"] = "ERROR"
            return self._finish(report, now)

        grouped = {}
        invalid_discoveries = []
        for discovered in tokens:
            if not isinstance(discovered, dict):
                invalid_discoveries.append((None, "Invalid token record."))
                continue
            address = discovered.get("token_address")
            if not isinstance(address, str) or not address.strip():
                invalid_discoveries.append((None, "Missing token address."))
                continue
            address = address.strip()
            if address not in grouped:
                grouped[address] = {
                    **deepcopy(discovered),
                    "token_address": address,
                    "pool_inventory": None,
                }
            aggregate = grouped[address]
            inventory = discovered.get("pool_inventory")
            if inventory is not None and not isinstance(inventory, dict):
                aggregate["_pool_inventory_error"] = (
                    "Pool inventory is malformed."
                )
            elif isinstance(inventory, dict):
                pools = inventory.get("pools")
                if not isinstance(pools, list):
                    aggregate["_pool_inventory_error"] = (
                        "Pool inventory has no valid pools list."
                    )
                else:
                    if aggregate["pool_inventory"] is None:
                        aggregate["pool_inventory"] = {
                            "source": inventory.get("source", "DexScreener"),
                            "coverage": inventory.get(
                                "coverage", "dexscreener_indexed_pools_only"
                            ),
                            # Indexed API responses cannot establish complete
                            # on-chain pool coverage.
                            "coverage_complete": False,
                            "token_address": address,
                            "pools": [],
                        }
                    known = {
                        pool.get("pair_address")
                        for pool in aggregate["pool_inventory"]["pools"]
                        if isinstance(pool, dict)
                    }
                    for pool in pools:
                        pair_address = (
                            pool.get("pair_address")
                            if isinstance(pool, dict) else None
                        )
                        if pair_address is None or pair_address not in known:
                            aggregate["pool_inventory"]["pools"].append(deepcopy(pool))
                            if pair_address is not None:
                                known.add(pair_address)

        if candidate_token_address is not None:
            selected = grouped.get(candidate_token_address)
            if selected is None:
                report["blocked_count"] += 1
                report["results"].append(self._blocked(
                    candidate_token_address,
                    "discovery",
                    "Selected token was not present in the current discovery response.",
                ))
                return self._finish(report, now)
            grouped = {candidate_token_address: selected}

        for address, reason in invalid_discoveries:
            report["blocked_count"] += 1
            report["results"].append(self._blocked(address, "discovery", reason))

        for address, discovered in grouped.items():

            result = {
                "token_address": address,
                "status": "PROCESSING",
                "discovery_record": deepcopy(discovered),
                "stages": {},
            }

            # Market analysis
            try:
                market_data = self._normalize_discovery_market_data(
                    address, discovered, now=now,
                )
                analysis = self.analyst.analyze(market_data)

                if not isinstance(analysis, dict):
                    raise TypeError("Analyst returned an invalid result.")

                # Keep raw selected-pool strategy metrics beside analyst
                # outputs; the analyst intentionally returns a summary only.
                token = {**market_data, **analysis}
                result["stages"]["market_analysis"] = analysis
                report["analysed_count"] += 1

            except Exception as exc:
                logger.exception("Market analysis failed for %s", address)
                result.update(self._blocked(address, "market_analysis", exc))
                report["blocked_count"] += 1
                report["results"].append(result)
                continue

            # Strategy evaluation
            try:
                self._set_agent_activity(
                    "strategy_lab", "RUNNING", cycle_id=cycle_id,
                    reason=f"Evaluating strategy for {address}.",
                    last_execution_at=datetime.now(timezone.utc).isoformat(),
                )
                signal = self.strategy.evaluate_token(token)

                if not isinstance(signal, dict):
                    raise TypeError("Strategy Lab returned an invalid signal.")

                result["stages"]["strategy"] = signal
                self._set_agent_activity(
                    "strategy_lab", "COMPLETED", cycle_id=cycle_id,
                    result={"token_address": address, "signal": signal.get("signal")},
                    reason="Strategy result recorded in the paper cycle.",
                )

            except Exception as exc:
                self._set_agent_activity(
                    "strategy_lab", "ERROR", cycle_id=cycle_id,
                    reason=f"Strategy evaluation failed ({type(exc).__name__}).",
                )
                logger.exception("Strategy evaluation failed for %s", address)
                result.update(self._blocked(address, "strategy", exc))
                report["blocked_count"] += 1
                report["results"].append(result)
                continue

            if signal.get("signal") != "BUY_CANDIDATE":
                result["status"] = "NOT_A_BUY_CANDIDATE"
                result["reason"] = "Strategy did not produce BUY_CANDIDATE."
                report["results"].append(result)
                continue

            report["candidate_count"] += 1

            # Token safety: missing evidence never becomes a pass.
            try:
                safety = self.safety_inspector.inspect(
                    address,
                    pool_inventory=discovered["pool_inventory"],
                )

                if not isinstance(safety, dict):
                    raise TypeError("Safety inspector returned an invalid result.")

                result["stages"]["token_safety"] = safety

            except Exception as exc:
                logger.exception("Safety inspection failed for %s", address)
                result.update(self._blocked(address, "token_safety", exc))
                report["blocked_count"] += 1
                report["results"].append(result)
                continue

            required_checks = (
                "mint_authority_revoked",
                "freeze_authority_revoked",
                "lp_locked_or_burned",
                "honeypot_check_passed",
            )

            failed = [
                key for key in required_checks
                if safety.get(key) is not True
            ]

            if failed:
                result.update(self._blocked(
                    address,
                    "token_safety",
                    "Safety evidence missing or failed: " + ", ".join(failed),
                ))
                report["blocked_count"] += 1
                report["results"].append(result)
                continue

            # Make verified mint metadata available to quote providers without
            # asking them to infer decimals from discovery or strategy data.
            # Only the identity-matched Solana RPC safety record can populate it.
            quote_token = dict(token)
            safety_evidence = safety.get("evidence")
            rpc_mint = safety_evidence.get("solana_rpc") if isinstance(safety_evidence, dict) else None
            if (
                isinstance(rpc_mint, dict)
                and rpc_mint.get("mint_address") == address
                and isinstance(rpc_mint.get("decimals"), int)
                and not isinstance(rpc_mint.get("decimals"), bool)
                and 0 <= rpc_mint["decimals"] <= 18
            ):
                quote_token["verified_mint_address"] = address
                quote_token["verified_token_decimals"] = rpc_mint["decimals"]
                quote_token["mint_metadata_context_slot"] = rpc_mint.get("slot")

            # A monitoring failure means existing exposure is uncertain.
            # Fail closed: do not evaluate or open new positions this cycle.
            if portfolio_monitoring_failed:
                result.update(self._blocked(
                    address,
                    "portfolio_monitoring",
                    "Existing positions could not be monitored. "
                    "New entries are blocked for this cycle.",
                ))
                report["blocked_count"] += 1
                report["results"].append(result)
                continue

            # Obtain the portfolio from the manager in production.
            if self.portfolio_manager is not None:
                try:
                    current_portfolio = (
                        self.portfolio_manager.get_portfolio(
                            market_quote_provider=portfolio_quote_provider,
                            now=now if fixed_cycle_time else None,
                        )
                    )

                    result["stages"]["portfolio"] = current_portfolio

                    if current_portfolio.get("valuation_complete") is not True:
                        raise ValueError(
                            "Portfolio valuation is incomplete. "
                            "Risk evaluation is blocked."
                        )

                except Exception as exc:
                    logger.exception("Portfolio valuation failed")
                    result.update(self._blocked(address, "portfolio", exc))
                    report["blocked_count"] += 1
                    report["results"].append(result)
                    continue

            else:
                # Backwards-compatible path for isolated unit tests.
                current_portfolio = portfolio

            if not isinstance(current_portfolio, dict):
                result.update(self._blocked(
                    address, "risk", "Portfolio snapshot is unavailable."
                ))
                report["blocked_count"] += 1
                report["results"].append(result)
                continue

            if not callable(market_snapshot_provider):
                result.update(self._blocked(
                    address, "risk", "Market snapshot provider is unavailable."
                ))
                report["blocked_count"] += 1
                report["results"].append(result)
                continue

            # Risk evaluation
            try:
                self._set_agent_activity(
                    "risk_command", "RUNNING", cycle_id=cycle_id,
                    reason=f"Evaluating risk for {address}.",
                    last_execution_at=datetime.now(timezone.utc).isoformat(),
                )
                market_snapshot = market_snapshot_provider(quote_token, signal)

                if not isinstance(market_snapshot, dict):
                    raise TypeError(
                        "Market snapshot provider returned invalid data."
                    )

                result["stages"]["risk_market_snapshot"] = market_snapshot
                if isinstance(market_snapshot.get("retrieved_at"), str):
                    report["last_successful_data_refresh_at"] = market_snapshot["retrieved_at"]
                risk_now = now if fixed_cycle_time else datetime.now(timezone.utc)

                approval = self.risk_command.evaluate(
                    signal=signal,
                    portfolio=current_portfolio,
                    token_safety=safety,
                    market_snapshot=market_snapshot,
                    signal_created_at=now.isoformat(),
                    now=risk_now,
                )

                if not isinstance(approval, dict):
                    raise TypeError("Risk Command returned an invalid decision.")

                result["stages"]["risk"] = approval
                self._set_agent_activity(
                    "risk_command", "COMPLETED", cycle_id=cycle_id,
                    result={
                        "token_address": address,
                        "decision": approval.get("decision"),
                        "reasons": approval.get("reasons", []),
                    },
                    reason="Risk decision recorded in the paper cycle.",
                )

            except Exception as exc:
                self._set_agent_activity(
                    "risk_command", "ERROR", cycle_id=cycle_id,
                    reason=f"Risk evaluation failed ({type(exc).__name__}).",
                )
                logger.exception("Risk evaluation failed for %s", address)
                result.update(self._blocked(address, "risk", exc))
                report["blocked_count"] += 1
                report["results"].append(result)
                continue

            if (
                approval.get("decision") != "APPROVE"
                or approval.get("approved") is not True
            ):
                result["status"] = "RISK_REJECTED"
                result["reason"] = approval.get(
                    "reasons", ["Risk rejected candidate."]
                )
                report["blocked_count"] += 1
                report["results"].append(result)
                continue

            if not execute_paper:
                result["status"] = "APPROVED_NOT_EXECUTED"
                result["reason"] = (
                    "Paper execution was not explicitly requested."
                )
                report["results"].append(result)
                continue

            if not callable(execution_quote_provider):
                result.update(self._blocked(
                    address,
                    "execution",
                    "Independent execution quote unavailable.",
                ))
                report["blocked_count"] += 1
                report["results"].append(result)
                continue

            # Execution quote and portfolio entry
            try:
                self._set_agent_activity(
                    "trade_executor", "RUNNING", cycle_id=cycle_id,
                    reason="Submitting an approved paper-only order.",
                    last_execution_at=datetime.now(timezone.utc).isoformat(),
                )
                quote = execution_quote_provider(quote_token, signal, approval)

                if not isinstance(quote, dict):
                    raise TypeError(
                        "Execution quote provider returned invalid data."
                    )

                result["stages"]["execution_quote"] = quote
                if isinstance(quote.get("retrieved_at"), str):
                    report["last_successful_data_refresh_at"] = quote["retrieved_at"]
                execution_now = now if fixed_cycle_time else datetime.now(timezone.utc)

                idempotency_key = self._idempotency_key(cycle_id, address)

                if self.portfolio_manager is not None:
                    exit_plan = signal.get("exit_plan")

                    if not isinstance(exit_plan, dict):
                        raise ValueError(
                            "Strategy did not supply a valid exit plan."
                        )

                    order = self.portfolio_manager.open_position(
                        risk_approval=approval,
                        execution_quote=quote,
                        idempotency_key=idempotency_key,
                        exit_plan=exit_plan,
                        strategy_id=signal.get("strategy_id"),
                        now=execution_now,
                        cycle_id=cycle_id,
                    )
                else:
                    # Legacy isolated-test path. Production API uses manager.
                    order = self.executor.execute_entry(
                        risk_approval=approval,
                        market_snapshot=quote,
                        idempotency_key=idempotency_key,
                        now=now,
                        cycle_id=cycle_id,
                    )

                result["stages"]["execution"] = order
                result["status"] = "PAPER_EXECUTED"
                report["executed_count"] += 1
                self._set_agent_activity(
                    "trade_executor", "COMPLETED", cycle_id=cycle_id,
                    result={"token_address": address, "status": "PAPER_EXECUTED"},
                    reason="Paper trade recorded through PortfolioManager.",
                )

            except Exception as exc:
                self._set_agent_activity(
                    "trade_executor", "ERROR", cycle_id=cycle_id,
                    reason=f"Paper execution failed ({type(exc).__name__}).",
                )
                logger.exception("Paper execution failed for %s", address)
                result.update(self._blocked(address, "execution", exc))
                report["blocked_count"] += 1

            report["results"].append(result)

        return self._finish(report, now)

    def _finish(self, report, now):
        report["agent_activity"] = self.get_agent_activity()
        try:
            report["audit"] = self.auditor.audit(
                self.executor,
                now=now,
            )
        except Exception as exc:
            logger.exception("Performance audit failed")
            report["errors"].append({
                "stage": "performance_audit",
                "error": str(exc),
            })

        if report["status"] != "ERROR":
            report["status"] = (
                "COMPLETED_WITH_ERRORS" if report["errors"] else "COMPLETED"
            )

        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        self._persist_cycle_report(report)
        if report.get("errors") and report["status"] == "COMPLETED":
            report["status"] = "COMPLETED_WITH_ERRORS"
        self.last_report = report
        return report

    def _persist_cycle_report(self, report):
        save_report = getattr(self.portfolio_manager, "save_cycle_report", None)
        if self.portfolio_manager is None or not callable(save_report):
            return
        try:
            save_report(report)
        except Exception as exc:
            logger.exception("Cycle report persistence failed")
            report.setdefault("errors", []).append({
                "stage": "cycle_report_persistence",
                "error": f"Cycle report persistence failed ({type(exc).__name__}).",
            })
