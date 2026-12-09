"""Central orchestration for the NEXUS AI trading pipeline."""

from __future__ import annotations

import hashlib
import logging
import uuid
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

    def run_cycle(
        self,
        *,
        portfolio=None,
        market_snapshot_provider=None,
        execution_quote_provider=None,
        portfolio_quote_provider=None,
        execute_paper=False,
        now=None,
    ):
        now = now or datetime.now(timezone.utc)

        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Cycle timestamp must be timezone-aware.")

        cycle_id = str(uuid.uuid4())

        report = {
            "cycle_id": cycle_id,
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
                            now=now,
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

        except Exception as exc:
            logger.exception("Token discovery failed")
            report["errors"].append({
                "stage": "discovery",
                "error": str(exc),
            })
            report["status"] = "ERROR"
            return self._finish(report, now)

        seen = set()

        for discovered in tokens:
            if not isinstance(discovered, dict):
                report["blocked_count"] += 1
                report["results"].append(
                    self._blocked(None, "discovery", "Invalid token record.")
                )
                continue

            address = discovered.get("token_address")

            if not isinstance(address, str) or not address.strip():
                report["blocked_count"] += 1
                report["results"].append(
                    self._blocked(None, "discovery", "Missing token address.")
                )
                continue

            if address in seen:
                continue

            seen.add(address)

            result = {
                "token_address": address,
                "status": "PROCESSING",
                "stages": {},
            }

            # Market analysis
            try:
                analysis = self.analyst.analyze(discovered)

                if not isinstance(analysis, dict):
                    raise TypeError("Analyst returned an invalid result.")

                token = {**discovered, **analysis}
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
                signal = self.strategy.evaluate_token(token)

                if not isinstance(signal, dict):
                    raise TypeError("Strategy Lab returned an invalid signal.")

                result["stages"]["strategy"] = signal

            except Exception as exc:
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
                safety = self.safety_inspector.inspect(address)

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
                            now=now,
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
                market_snapshot = market_snapshot_provider(token, signal)

                if not isinstance(market_snapshot, dict):
                    raise TypeError(
                        "Market snapshot provider returned invalid data."
                    )

                result["stages"]["risk_market_snapshot"] = market_snapshot

                approval = self.risk_command.evaluate(
                    signal=signal,
                    portfolio=current_portfolio,
                    token_safety=safety,
                    market_snapshot=market_snapshot,
                    signal_created_at=now.isoformat(),
                    now=now,
                )

                if not isinstance(approval, dict):
                    raise TypeError("Risk Command returned an invalid decision.")

                result["stages"]["risk"] = approval

            except Exception as exc:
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
                quote = execution_quote_provider(token, signal, approval)

                if not isinstance(quote, dict):
                    raise TypeError(
                        "Execution quote provider returned invalid data."
                    )

                result["stages"]["execution_quote"] = quote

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
                        now=now,
                    )
                else:
                    # Legacy isolated-test path. Production API uses manager.
                    order = self.executor.execute_entry(
                        risk_approval=approval,
                        market_snapshot=quote,
                        idempotency_key=idempotency_key,
                        now=now,
                    )

                result["stages"]["execution"] = order
                result["status"] = "PAPER_EXECUTED"
                report["executed_count"] += 1

            except Exception as exc:
                logger.exception("Paper execution failed for %s", address)
                result.update(self._blocked(address, "execution", exc))
                report["blocked_count"] += 1

            report["results"].append(result)

        return self._finish(report, now)

    def _finish(self, report, now):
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
        return report
