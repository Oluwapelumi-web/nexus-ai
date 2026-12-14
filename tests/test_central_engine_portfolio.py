from datetime import datetime, timedelta, timezone

import pytest

from agents.central_engine import CentralEngine
from agents.portfolio_manager import PortfolioManager
from agents.trade_executor import PaperTradeExecutor


NOW = datetime.now(timezone.utc)
TOKEN = "CentralEnginePortfolioToken"


class FakeDiscovery:
    def discover(self):
        return [{
            "chain": "solana",
            "token_address": TOKEN,
            "token_symbol": "TEST",
            "price_usd": 1.0,
            "liquidity_usd": 50000.0,
            "volume_24h_usd": 30000.0,
            "price_change_1h_pct": 8.0,
            "price_change_6h_pct": 15.0,
            "price_change_24h_pct": 40.0,
            "buys_1h": 120,
            "sells_1h": 60,
        }]


class FakeAnalyst:
    def analyze(self, token):
        return {"analysis_status": "complete"}


class FakeStrategy:
    def evaluate_token(self, token):
        return {
            "signal": "BUY_CANDIDATE",
            "score": 80,
            "strategy_id": "integration-test-strategy",
            "token_address": token["token_address"],
            "reference_price_usd": 1.0,
            "exit_plan": {
                "stop_loss_pct": 12,
                "take_profit_pct": 25,
                "maximum_holding_minutes": 240,
            },
        }


class FakeSafety:
    def inspect(self, token_address, pool_inventory=None):
        return {
            "token_address": token_address,
            "checked_at": NOW.isoformat(),
            "mint_authority_revoked": True,
            "freeze_authority_revoked": True,
            "lp_locked_or_burned": True,
            "honeypot_check_passed": True,
        }


class FakeRisk:
    def __init__(self):
        self.calls = []

    def evaluate(self, **kwargs):
        self.calls.append(kwargs)

        signal = kwargs["signal"]
        return {
            "decision": "APPROVE",
            "approved": True,
            "execution_authorized": False,
            "token_address": signal["token_address"],
            "position": {
                "notional_usd": 10.0,
                "reference_entry_price_usd": 1.0,
            },
        }


class FakeAuditor:
    def audit(self, executor, now=None):
        return {
            "status": "COMPLETE",
            "mode": "paper",
            "live_execution_enabled": False,
        }


def make_quote(
    price=1.0,
    observed_at=None,
):
    return {
        "chain": "solana",
        "token_address": TOKEN,
        "observed_at": (observed_at or NOW).isoformat(),
        "price_usd": price,
        "slippage_pct": 0.1,
        "fee_pct": 0.1,
        "network_fee_usd": 0.01,
        "token_decimals": 6,
    }


def make_market_snapshot(token, signal):
    return {
        "chain": "solana",
        "token_address": token["token_address"],
        "observed_at": NOW.isoformat(),
        "price_usd": 1.0,
        "liquidity_usd": 50000.0,
        "slippage_pct": 0.1,
    }


def make_engine(tmp_path):
    executor = PaperTradeExecutor(starting_balance_usd=1000.0)
    manager = PortfolioManager(
        executor=executor,
        database_path=str(tmp_path / "integration.sqlite3"),
    )
    risk = FakeRisk()

    engine = CentralEngine(
        discovery=FakeDiscovery(),
        analyst=FakeAnalyst(),
        strategy=FakeStrategy(),
        safety_inspector=FakeSafety(),
        risk_command=risk,
        executor=executor,
        portfolio_manager=manager,
        auditor=FakeAuditor(),
    )

    return engine, executor, manager, risk


def run_entry_cycle(
    engine,
    *,
    now=NOW,
    portfolio_quote_provider=None,
):
    return engine.run_cycle(
        market_snapshot_provider=make_market_snapshot,
        execution_quote_provider=lambda token, signal, approval: make_quote(
            observed_at=now
        ),
        portfolio_quote_provider=portfolio_quote_provider,
        execute_paper=True,
        now=now,
    )


def test_engine_and_manager_share_the_exact_same_executor(tmp_path):
    engine, executor, manager, risk = make_engine(tmp_path)

    assert engine.executor is executor
    assert engine.portfolio_manager is manager
    assert manager.executor is executor


def test_engine_opens_position_through_portfolio_manager(tmp_path):
    engine, executor, manager, risk = make_engine(tmp_path)

    report = run_entry_cycle(engine)

    assert report["executed_count"] == 1
    assert report["blocked_count"] == 0
    assert report["results"][0]["status"] == "PAPER_EXECUTED"
    assert report["cycle_type"] == "paper_trading"
    assert report["agent_activity"]["strategy_lab"]["cycle_id"] == report["cycle_id"]
    assert report["agent_activity"]["risk_command"]["state"] == "COMPLETED"
    assert report["agent_activity"]["trade_executor"]["state"] == "COMPLETED"

    portfolio = executor.get_portfolio()
    assert portfolio["open_position_count"] == 1

    position = next(iter(executor.positions.values()))
    assert position["status"] == "OPEN"
    assert position["exit_plan"]["stop_loss_pct"] == 12
    assert position["exit_plan"]["take_profit_pct"] == 25
    assert position["strategy_id"] == "integration-test-strategy"

    history = executor.get_trade_history()
    assert len(history) == 1
    assert history[0]["side"] == "BUY"
    assert history[0]["cycle_id"] == report["cycle_id"]
    assert history[0]["originating_cycle_id"] == report["cycle_id"]
    assert position["cycle_id"] == report["cycle_id"]

    assert report["live_execution_enabled"] is False


def test_position_and_trade_history_survive_manager_restart(tmp_path):
    engine, executor, manager, risk = make_engine(tmp_path)

    report = run_entry_cycle(engine)
    assert report["executed_count"] == 1

    original_position = next(iter(executor.positions.values()))
    position_id = original_position["position_id"]
    original_cash = executor.cash_balance_usd

    restored_executor = PaperTradeExecutor(starting_balance_usd=1000.0)
    restored_manager = PortfolioManager(
        executor=restored_executor,
        database_path=str(tmp_path / "integration.sqlite3"),
    )

    restored_position = restored_executor.positions[position_id]

    assert restored_position["status"] == "OPEN"
    assert restored_position["strategy_id"] == "integration-test-strategy"
    assert restored_position["exit_plan"]["stop_loss_pct"] == 12
    assert restored_executor.cash_balance_usd == pytest.approx(original_cash)
    assert len(restored_executor.get_trade_history()) == 1
    restored_engine = CentralEngine(
        executor=restored_executor, portfolio_manager=restored_manager,
    )
    retained = restored_engine.last_report
    assert retained["cycle_type"] == "paper_trading"
    assert retained["executed_count"] == 1
    assert retained["audit"]["live_execution_enabled"] is False


def test_cycle_report_store_keeps_intelligence_and_paper_records_separate(tmp_path):
    executor = PaperTradeExecutor(starting_balance_usd=1000.0)
    manager = PortfolioManager(
        executor=executor, database_path=str(tmp_path / "reports.sqlite3"),
    )
    manager.save_cycle_report({
        "cycle_id": "intelligence-1", "cycle_type": "intelligence_only",
        "started_at": NOW.isoformat(), "finished_at": NOW.isoformat(),
        "trading_executed": False,
    })
    manager.save_cycle_report({
        "cycle_id": "paper-1", "cycle_type": "paper_trading",
        "started_at": NOW.isoformat(), "finished_at": NOW.isoformat(),
        "executed_count": 1,
    })

    assert manager.get_latest_cycle_report("intelligence_only")["cycle_id"] == "intelligence-1"
    assert manager.get_latest_cycle_report("paper_trading")["cycle_id"] == "paper-1"
    assert {item["cycle_type"] for item in manager.get_cycle_reports()} == {
        "intelligence_only", "paper_trading",
    }


def test_missing_existing_position_quote_blocks_new_risk_evaluation(tmp_path):
    engine, executor, manager, risk = make_engine(tmp_path)

    first_report = run_entry_cycle(engine)
    assert first_report["executed_count"] == 1

    previous_risk_calls = len(risk.calls)

    second_report = run_entry_cycle(
        engine,
        now=NOW + timedelta(seconds=2),
    )

    assert second_report["executed_count"] == 0
    assert second_report["blocked_count"] == 1
    assert second_report["results"][0]["blocked_at"] == "portfolio"
    assert len(risk.calls) == previous_risk_calls


def test_stale_existing_position_quote_blocks_new_risk_evaluation(tmp_path):
    engine, executor, manager, risk = make_engine(tmp_path)

    first_report = run_entry_cycle(engine)
    assert first_report["executed_count"] == 1

    previous_risk_calls = len(risk.calls)
    stale_time = NOW - timedelta(minutes=5)

    second_report = run_entry_cycle(
        engine,
        now=NOW + timedelta(seconds=2),
        portfolio_quote_provider=lambda position: make_quote(
            observed_at=stale_time
        ),
    )

    assert second_report["executed_count"] == 0
    assert second_report["blocked_count"] == 1
    assert second_report["results"][0]["blocked_at"] == "portfolio"
    assert len(risk.calls) == previous_risk_calls


def test_monitoring_exception_blocks_all_new_entries_for_cycle(
    tmp_path,
    monkeypatch,
):
    engine, executor, manager, risk = make_engine(tmp_path)

    first_report = run_entry_cycle(engine)
    assert first_report["executed_count"] == 1

    previous_risk_calls = len(risk.calls)

    def failed_monitoring(*args, **kwargs):
        raise RuntimeError("Portfolio quote service unavailable")

    monkeypatch.setattr(
        manager,
        "monitor_positions",
        failed_monitoring,
    )

    second_report = run_entry_cycle(
        engine,
        now=NOW + timedelta(seconds=2),
        portfolio_quote_provider=lambda position: make_quote(
            observed_at=NOW + timedelta(seconds=2)
        ),
    )

    assert second_report["executed_count"] == 0
    assert second_report["blocked_count"] == 1
    assert second_report["results"][0]["blocked_at"] == (
        "portfolio_monitoring"
    )
    assert len(risk.calls) == previous_risk_calls
    assert any(
        error["stage"] == "portfolio_monitoring"
        for error in second_report["errors"]
    )


def test_engine_rejects_different_executor_from_manager(tmp_path):
    manager_executor = PaperTradeExecutor(starting_balance_usd=1000.0)
    manager = PortfolioManager(
        executor=manager_executor,
        database_path=str(tmp_path / "mismatch.sqlite3"),
    )

    with pytest.raises(ValueError, match="same executor instance"):
        CentralEngine(
            executor=PaperTradeExecutor(),
            portfolio_manager=manager,
        )
