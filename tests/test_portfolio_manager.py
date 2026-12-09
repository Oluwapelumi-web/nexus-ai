from datetime import datetime, timedelta, timezone

import pytest

from agents.trade_executor import PaperTradeExecutor
from agents.portfolio_manager import PortfolioManager


NOW = datetime.now(timezone.utc)
TOKEN = "PortfolioTestToken"


def approval():
    return {
        "decision": "APPROVE",
        "approved": True,
        "execution_authorized": False,
        "token_address": TOKEN,
        "position": {
            "notional_usd": 100,
            "reference_entry_price_usd": 1.0,
        },
    }


def quote(price=1.0, observed_at=None):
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


def open_manager(tmp_path):
    executor = PaperTradeExecutor(starting_balance_usd=1000)
    manager = PortfolioManager(
        executor,
        str(tmp_path / "paper.sqlite3"),
    )
    result = manager.open_position(
        risk_approval=approval(),
        execution_quote=quote(),
        idempotency_key="portfolio-entry-1",
        exit_plan={
            "stop_loss_pct": 10,
            "take_profit_pct": 20,
            "maximum_holding_minutes": 60,
        },
        strategy_id="strategy-test",
        now=NOW,
    )
    return manager, result


def test_open_position_stores_exit_plan_and_persists(tmp_path):
    manager, result = open_manager(tmp_path)

    position_id = result["position"]["position_id"]
    position = manager.executor.positions[position_id]

    assert position["exit_plan"]["stop_loss_pct"] == 10
    assert position["exit_plan"]["take_profit_pct"] == 20
    assert position["strategy_id"] == "strategy-test"

    restored_executor = PaperTradeExecutor(starting_balance_usd=1000)
    restored = PortfolioManager(
        restored_executor,
        str(tmp_path / "paper.sqlite3"),
    )

    assert restored.executor.positions[position_id]["status"] == "OPEN"
    assert restored.executor.cash_balance_usd == manager.executor.cash_balance_usd


def test_invalid_exit_plan_does_not_open_position(tmp_path):
    executor = PaperTradeExecutor()
    manager = PortfolioManager(executor, str(tmp_path / "paper.sqlite3"))

    with pytest.raises(Exception):
        manager.open_position(
            approval(),
            quote(),
            "bad-exit-plan",
            {
                "stop_loss_pct": 100,
                "take_profit_pct": 20,
                "maximum_holding_minutes": 60,
            },
            now=NOW,
        )

    assert executor.get_portfolio()["open_position_count"] == 0


def test_take_profit_closes_position(tmp_path):
    manager, result = open_manager(tmp_path)
    position_id = result["position"]["position_id"]

    report = manager.monitor_positions(
        lambda position: quote(price=1.25),
        now=NOW + timedelta(seconds=2),
    )

    assert report["closed"] == 1
    assert report["positions"][0]["reason"] == "TAKE_PROFIT"
    assert manager.executor.positions[position_id]["status"] == "CLOSED"


def test_stop_loss_closes_position(tmp_path):
    manager, result = open_manager(tmp_path)

    report = manager.monitor_positions(
        lambda position: quote(price=0.85),
        now=NOW + timedelta(seconds=2),
    )

    assert report["closed"] == 1
    assert report["positions"][0]["reason"] == "STOP_LOSS"


def test_maximum_holding_time_closes_position(tmp_path):
    manager, result = open_manager(tmp_path)

    exit_time = NOW + timedelta(minutes=61)

    report = manager.monitor_positions(
        lambda position: quote(
            price=1.0,
            observed_at=exit_time,
        ),
        now=exit_time,
    )

    assert report["closed"] == 1
    assert report["positions"][0]["status"] == "CLOSED"
    assert report["positions"][0]["reason"] == "MAX_HOLDING_TIME"

def test_stale_quote_does_not_close_position(tmp_path):
    manager, result = open_manager(tmp_path)

    report = manager.monitor_positions(
        lambda position: quote(
            price=0.5,
            observed_at=NOW - timedelta(minutes=5),
        ),
        now=NOW,
    )

    assert report["closed"] == 0
    assert report["positions"][0]["status"] == "BLOCKED"
    assert manager.executor.get_portfolio()["open_position_count"] == 1


def test_portfolio_valuation_uses_fresh_quotes(tmp_path):
    manager, result = open_manager(tmp_path)

    portfolio = manager.get_portfolio(
        lambda position: quote(price=1.10),
        now=NOW + timedelta(seconds=2),
    )

    assert portfolio["valuation_complete"] is True
    assert portfolio["equity_usd"] is not None
    assert portfolio["current_exposure_usd"] > 0
    assert portfolio["daily_pnl_usd"] == pytest.approx(0)


def test_missing_quote_does_not_invent_equity(tmp_path):
    manager, result = open_manager(tmp_path)

    portfolio = manager.get_portfolio(now=NOW)

    assert portfolio["valuation_complete"] is False
    assert portfolio["equity_usd"] is None
    assert portfolio["current_exposure_usd"] is None
    assert portfolio["daily_pnl_usd"] is None


def test_close_is_persisted_across_restart(tmp_path):
    manager, result = open_manager(tmp_path)
    position_id = result["position"]["position_id"]

    manager.monitor_positions(
        lambda position: quote(price=1.25),
        now=NOW + timedelta(seconds=2),
    )

    restored = PortfolioManager(
        PaperTradeExecutor(),
        str(tmp_path / "paper.sqlite3"),
    )

    assert restored.executor.positions[position_id]["status"] == "CLOSED"
    assert restored.executor.get_portfolio()["open_position_count"] == 0
    assert len(restored.executor.get_trade_history()) == 2


def test_future_quote_does_not_close_position(tmp_path):
    manager, result = open_manager(tmp_path)

    report = manager.monitor_positions(
        lambda position: quote(
            price=0.5,
            observed_at=NOW + timedelta(minutes=1),
        ),
        now=NOW,
    )

    assert report["closed"] == 0
    assert report["positions"][0]["status"] == "BLOCKED"
