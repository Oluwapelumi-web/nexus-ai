import json
import sqlite3
import stat
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from agents.performance_auditor import PerformanceAuditor
from agents.trade_executor import PaperTradeExecutor
from agents.portfolio_manager import PortfolioManager, PortfolioManagerError
from config.settings import Settings, load_settings
import agents.trade_executor as trade_executor_module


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


def test_paper_database_file_is_restricted_to_owner(tmp_path):
    database = tmp_path / "private-paper.sqlite3"
    PortfolioManager(PaperTradeExecutor(starting_balance_usd=1000), str(database))

    assert stat.S_IMODE(database.stat().st_mode) == 0o600


def test_paper_database_symlink_is_rejected_without_touching_target(tmp_path):
    target = tmp_path / "existing.sqlite3"
    target.write_bytes(b"preserve-existing-file")
    link = tmp_path / "paper.sqlite3"
    link.symlink_to(target)

    with pytest.raises(PortfolioManagerError, match="regular file"):
        PortfolioManager(PaperTradeExecutor(starting_balance_usd=1000), str(link))

    assert target.read_bytes() == b"preserve-existing-file"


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


@pytest.mark.parametrize("bad_value", [0, -100, "0", "-50", "abc", "", "true", True, "nan", "inf"])
def test_invalid_paper_starting_balance_is_rejected(monkeypatch, bad_value):
    if isinstance(bad_value, str):
        monkeypatch.setenv("PAPER_STARTING_BALANCE", bad_value)
        with pytest.raises(ValidationError):
            load_settings()
    else:
        with pytest.raises(ValidationError):
            Settings(paper_starting_balance=bad_value)


def test_paper_starting_balance_has_central_default_and_environment_override():
    assert Settings(_env_file=None).paper_starting_balance == 2000.0
    assert Settings(_env_file=None, PAPER_STARTING_BALANCE="2750.5").paper_starting_balance == 2750.5


def test_existing_empty_account_reconciles_to_configured_starting_balance(tmp_path):
    db_path = tmp_path / "legacy_empty.sqlite3"
    PortfolioManager(PaperTradeExecutor(starting_balance_usd=1000.0), str(db_path))

    changed_executor = PaperTradeExecutor(starting_balance_usd=2000.0)
    changed_manager = PortfolioManager(changed_executor, str(db_path))

    assert changed_executor.starting_balance_usd == 2000.0
    assert changed_executor.cash_balance_usd == 2000.0
    assert changed_manager.get_portfolio()["baseline_adjustment_count"] == 1
    assert changed_executor.get_portfolio()["baseline_adjustments"][0]["adjustment_type"] == "EMPTY_ACCOUNT_RECONCILIATION"


def test_active_account_baseline_adjustment_preserves_history_and_pnl(tmp_path):
    manager, entry = open_manager(tmp_path)
    position_id = entry["position"]["position_id"]
    marked = manager.get_portfolio(lambda position: quote(price=1.25), now=NOW)
    assert marked["valuation_complete"] is True
    date_key = NOW.date().isoformat()
    manager.daily_baselines[date_key] = marked["equity_usd"] - 24.5055
    manager._persist()
    original_history = manager.executor.get_trade_history()
    original_position = manager.executor.positions[position_id].copy()

    adjustment = manager.adjust_configured_starting_balance(2500.0)
    after = manager.get_portfolio(lambda position: quote(price=1.25), now=NOW)

    assert adjustment["adjustment_type"] == "ACTIVE_ACCOUNT_BASELINE_ADJUSTMENT"
    assert after["daily_pnl_usd"] == pytest.approx(24.5055)
    assert manager.executor.get_trade_history() == original_history
    assert manager.executor.positions[position_id] == original_position
    assert manager.executor.get_portfolio()["baseline_adjustments"][-1]["treated_as_trading_pnl"] is False
    assert manager.executor.get_portfolio()["baseline_adjustments"][-1]["treated_as_deposit"] is False



def test_existing_active_account_keeps_persisted_balances_after_config_change(tmp_path):
    db_path = tmp_path / "active.sqlite3"
    executor = PaperTradeExecutor(starting_balance_usd=1000.0)
    manager = PortfolioManager(executor, str(db_path))
    entry = manager.open_position(
        risk_approval=approval(), execution_quote=quote(),
        idempotency_key="active-entry-1",
        exit_plan={"stop_loss_pct": 10, "take_profit_pct": 20, "maximum_holding_minutes": 60},
        strategy_id="strategy-test", now=NOW,
    )
    original_cash = executor.cash_balance_usd

    changed_executor = PaperTradeExecutor(starting_balance_usd=2500.0)
    changed_manager = PortfolioManager(changed_executor, str(db_path))

    assert changed_executor.starting_balance_usd == 1000.0
    assert changed_executor.cash_balance_usd == pytest.approx(original_cash)
    assert changed_executor.get_portfolio()["baseline_adjustment_count"] == 0
    assert changed_executor.get_portfolio()["open_position_count"] == 1
    assert entry["position"]["position_id"] in changed_executor.positions
    assert changed_manager.get_portfolio()["starting_balance_usd"] == 1000.0
    assert len(changed_executor.get_trade_history()) == 1



def test_config_change_does_not_adjust_active_account_cash(tmp_path):
    db_path = tmp_path / "open_pos.sqlite3"
    executor = PaperTradeExecutor(starting_balance_usd=1000.0)
    manager = PortfolioManager(executor, str(db_path))
    large_approval = approval()
    large_approval["position"]["notional_usd"] = 800.0
    manager.open_position(
        risk_approval=large_approval, execution_quote=quote(),
        idempotency_key="large-entry-1",
        exit_plan={"stop_loss_pct": 10, "take_profit_pct": 20, "maximum_holding_minutes": 60},
        strategy_id="strategy-test", now=NOW,
    )
    persisted_cash = executor.cash_balance_usd

    restored = PaperTradeExecutor(starting_balance_usd=100.0)
    PortfolioManager(restored, str(db_path))

    assert restored.starting_balance_usd == 1000.0
    assert restored.cash_balance_usd == pytest.approx(persisted_cash)
    assert restored.get_portfolio()["open_position_count"] == 1



def test_env_change_reconciles_empty_portfolio_and_initializes_new_portfolio(tmp_path, monkeypatch):
    existing_path = tmp_path / "env_existing.sqlite3"
    monkeypatch.setenv("PAPER_STARTING_BALANCE", "2000")
    first_settings = load_settings()
    first = PaperTradeExecutor(starting_balance_usd=first_settings.paper_starting_balance)
    PortfolioManager(first, str(existing_path))

    monkeypatch.setenv("PAPER_STARTING_BALANCE", "3250")
    changed_settings = load_settings()
    restored = PaperTradeExecutor(starting_balance_usd=changed_settings.paper_starting_balance)
    PortfolioManager(restored, str(existing_path))

    new_path = tmp_path / "env_new.sqlite3"
    new_executor = PaperTradeExecutor(starting_balance_usd=changed_settings.paper_starting_balance)
    new_manager = PortfolioManager(new_executor, str(new_path))

    assert first.starting_balance_usd == 2000.0
    assert restored.starting_balance_usd == 3250.0
    assert restored.cash_balance_usd == 3250.0
    assert restored.get_portfolio()["baseline_adjustment_count"] == 1
    assert new_executor.starting_balance_usd == 3250.0
    assert new_manager.get_portfolio()["cash_balance_usd"] == 3250.0


def test_executor_default_uses_central_setting_for_new_accounts(monkeypatch):
    monkeypatch.setattr(
        trade_executor_module, "settings", Settings(paper_starting_balance=2468.5),
    )
    executor = PaperTradeExecutor()
    assert executor.starting_balance_usd == 2468.5
    assert executor.cash_balance_usd == 2468.5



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
