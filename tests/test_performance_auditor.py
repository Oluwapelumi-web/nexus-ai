from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from agents.performance_auditor import (
    PerformanceAuditor,
    PerformanceAuditorConfig,
    PerformanceAuditorError,
)
from agents.trade_executor import PaperTradeExecutor
from config.settings import settings


NOW = datetime(2026, 12, 5, 22, 33, 43, tzinfo=timezone.utc)
TOKEN = "ExampleTokenAddress"


def make_market(price=1.0, now=NOW):
    return {
        "chain": "solana",
        "token_address": TOKEN,
        "price_usd": price,
        "slippage_pct": 1.0,
        "fee_pct": 0.5,
        "network_fee_usd": 0.01,
        "token_decimals": 6,
        "observed_at": now,
    }


def make_executor():
    executor = PaperTradeExecutor(starting_balance_usd=1000.0)
    approval = {
        "decision": "APPROVE",
        "approved": True,
        "execution_authorized": False,
        "token_address": TOKEN,
        "position": {
            "notional_usd": 100.0,
            "reference_entry_price_usd": 1.0,
        },
    }
    entry = executor.execute_entry(
        approval, make_market(), "entry-1", NOW
    )
    return executor, entry


def close(executor, entry, price, key="exit-1"):
    return executor.close_position(
        entry["position"]["position_id"],
        make_market(price, NOW),
        key,
        NOW,
    )


def test_empty_executor_has_zero_performance():
    executor = PaperTradeExecutor()
    report = PerformanceAuditor().audit(executor, now=NOW)

    assert settings.paper_starting_balance == 2000.0
    assert report["status"] == "COMPLETE"
    assert report["summary"]["completed_trades"] == 0
    assert report["summary"]["realized_pnl_usd"] == 0
    assert report["summary"]["win_rate_pct"] == 0
    assert report["summary"]["total_equity_usd"] == settings.paper_starting_balance
    assert report["summary"]["baseline_adjustment_count"] == 0
    assert report["summary"]["net_baseline_adjustment_usd"] == 0.0


def test_open_position_is_valued_from_fresh_market_snapshot():
    executor, entry = make_executor()
    report = PerformanceAuditor().audit(
        executor,
        {TOKEN: make_market(1.10)},
        NOW,
    )

    summary = report["summary"]
    assert summary["open_positions"] == 1
    assert summary["valuation_complete"] is True
    assert summary["total_equity_usd"] is not None
    assert report["open_positions"][0]["valuation_status"] == "VALUED"


def test_missing_market_price_does_not_invent_equity():
    executor, _ = make_executor()
    report = PerformanceAuditor().audit(executor, now=NOW)

    assert report["summary"]["valuation_complete"] is False
    assert report["summary"]["total_equity_usd"] is None
    assert report["summary"]["unrealized_pnl_usd"] is None


def test_stale_market_price_is_not_used():
    executor, _ = make_executor()
    stale = make_market(
        1.20,
        NOW - timedelta(seconds=120),
    )

    report = PerformanceAuditor().audit(
        executor, {TOKEN: stale}, NOW
    )

    assert report["summary"]["valuation_complete"] is False
    assert report["open_positions"][0]["valuation_status"] == "UNAVAILABLE"


def test_future_market_price_is_not_used():
    executor, _ = make_executor()
    future = make_market(
        1.20,
        NOW + timedelta(seconds=10),
    )

    report = PerformanceAuditor().audit(
        executor, {TOKEN: future}, NOW
    )

    assert report["summary"]["valuation_complete"] is False


def test_profitable_trade_is_calculated_independently():
    executor, entry = make_executor()
    close(executor, entry, 1.20)

    report = PerformanceAuditor().audit(executor, now=NOW)
    summary = report["summary"]

    assert report["status"] == "COMPLETE"
    assert summary["completed_trades"] == 1
    assert summary["winning_trades"] == 1
    assert summary["losing_trades"] == 0
    assert summary["win_rate_pct"] == 100
    assert summary["realized_pnl_usd"] > 0


def test_losing_trade_is_counted_correctly():
    executor, entry = make_executor()
    close(executor, entry, 0.80)

    report = PerformanceAuditor().audit(executor, now=NOW)
    summary = report["summary"]

    assert summary["losing_trades"] == 1
    assert summary["winning_trades"] == 0
    assert summary["realized_pnl_usd"] < 0
    assert summary["average_loss_usd"] < 0


def test_fees_include_both_entry_and_exit():
    executor, entry = make_executor()
    close(executor, entry, 1.10)

    report = PerformanceAuditor().audit(executor, now=NOW)
    summary = report["summary"]

    assert summary["total_trading_fees_usd"] > 0
    assert summary["total_network_fees_usd"] > 0
    assert summary["total_fees_usd"] == pytest.approx(
        summary["total_trading_fees_usd"]
        + summary["total_network_fees_usd"]
    )


def test_open_position_fees_are_included_in_total_fees():
    executor, _ = make_executor()
    report = PerformanceAuditor().audit(executor, now=NOW)

    assert report["summary"]["total_fees_usd"] > 0


def test_two_closed_trades_produce_win_rate_and_drawdown():
    executor, first = make_executor()
    close(executor, first, 1.20, "exit-1")

    approval = {
        "decision": "APPROVE",
        "approved": True,
        "execution_authorized": False,
        "token_address": TOKEN,
        "position": {
            "notional_usd": 100.0,
            "reference_entry_price_usd": 1.0,
        },
    }
    second = executor.execute_entry(
        approval, make_market(), "entry-2", NOW
    )
    close(executor, second, 0.70, "exit-2")

    report = PerformanceAuditor().audit(executor, now=NOW)
    summary = report["summary"]

    assert summary["completed_trades"] == 2
    assert summary["winning_trades"] == 1
    assert summary["losing_trades"] == 1
    assert summary["win_rate_pct"] == 50
    assert summary["max_closed_trade_drawdown_usd"] > 0


def test_profit_factor_is_none_when_no_losses():
    executor, entry = make_executor()
    close(executor, entry, 1.20)

    report = PerformanceAuditor().audit(executor, now=NOW)
    assert report["summary"]["profit_factor"] is None


def test_profit_factor_is_none_when_no_completed_trades():
    executor = PaperTradeExecutor()
    report = PerformanceAuditor().audit(executor, now=NOW)

    assert report["summary"]["profit_factor"] is None


def test_strategy_attribution_is_reported_unavailable():
    executor, entry = make_executor()
    close(executor, entry, 1.20)

    report = PerformanceAuditor().audit(executor, now=NOW)

    assert report["summary"]["strategy_attribution_available"] is False
    assert report["strategy_performance"] == {}


def test_trade_history_is_not_modified():
    executor, entry = make_executor()
    close(executor, entry, 1.20)

    before = executor.get_trade_history()
    PerformanceAuditor().audit(executor, now=NOW)
    after = executor.get_trade_history()

    assert before == after


def test_portfolio_is_not_modified():
    executor, entry = make_executor()
    close(executor, entry, 1.20)

    before = executor.get_portfolio()
    PerformanceAuditor().audit(executor, now=NOW)
    after = executor.get_portfolio()

    assert before == after


def test_tampered_recorded_pnl_fails_integrity_check():
    executor, entry = make_executor()
    close(executor, entry, 1.20)

    executor.trades[-1]["realized_pnl_usd"] += 50

    report = PerformanceAuditor().audit(executor, now=NOW)

    assert report["status"] == "INTEGRITY_FAILED"
    assert report["data_integrity"]["passed"] is False
    assert any(
        "P&L does not reconcile" in error
        for error in report["data_integrity"]["errors"]
    )


def test_cash_balance_mismatch_fails_integrity_check():
    executor, _ = make_executor()
    executor.cash_balance_usd += 25

    report = PerformanceAuditor().audit(executor, now=NOW)

    assert report["status"] == "INTEGRITY_FAILED"
    assert any(
        "cash balance does not reconcile" in error
        for error in report["data_integrity"]["errors"]
    )


def test_duplicate_order_id_fails_integrity_check():
    executor, _ = make_executor()
    executor.trades.append(deepcopy(executor.trades[0]))

    report = PerformanceAuditor().audit(executor, now=NOW)

    assert report["status"] == "INTEGRITY_FAILED"
    assert any(
        "Duplicate order ID" in error
        for error in report["data_integrity"]["errors"]
    )


def test_invalid_executor_is_rejected():
    with pytest.raises(PerformanceAuditorError):
        PerformanceAuditor().audit(object(), now=NOW)


def test_invalid_market_snapshots_type_is_rejected():
    executor = PaperTradeExecutor()

    with pytest.raises(PerformanceAuditorError):
        PerformanceAuditor().audit(
            executor, market_snapshots=[], now=NOW
        )


def test_invalid_configuration_is_rejected():
    with pytest.raises(PerformanceAuditorError):
        PerformanceAuditorConfig(
            max_market_data_age_seconds=0
        )


def test_live_execution_flag_must_remain_false():
    executor = PaperTradeExecutor()
    executor.get_portfolio = lambda: {
        "mode": "paper",
        "live_execution_enabled": True,
        "starting_balance_usd": 1000,
        "cash_balance_usd": 1000,
        "open_positions": [],
        "open_position_count": 0,
    }

    report = PerformanceAuditor().audit(executor, now=NOW)

    assert report["status"] == "INTEGRITY_FAILED"
    assert any(
        "Live execution" in error
        for error in report["data_integrity"]["errors"]
    )


def test_closed_trade_report_contains_position_details():
    executor, entry = make_executor()
    close(executor, entry, 1.20)

    report = PerformanceAuditor().audit(executor, now=NOW)
    trade = report["completed_trades"][0]

    assert trade["position_id"] == entry["position"]["position_id"]
    assert trade["token_address"] == TOKEN
    assert trade["entry_cost_usd"] > 0
    assert trade["net_exit_proceeds_usd"] > 0


def test_open_position_ledger_mismatch_fails_integrity():
    executor, _ = make_executor()
    executor.positions.clear()

    report = PerformanceAuditor().audit(executor, now=NOW)

    assert report["status"] == "INTEGRITY_FAILED"
    assert any(
        "Open positions do not reconcile" in error
        for error in report["data_integrity"]["errors"]
    )


def test_baseline_adjustment_preserves_realized_pnl_and_reconciles_cash():
    executor, entry = make_executor()
    close_res = close(executor, entry, 1.20)
    realized = close_res["order"]["realized_pnl_usd"]

    adjustment = executor.reconcile_starting_balance(2000.0, now=NOW)
    assert adjustment["delta_usd"] == 1000.0
    assert adjustment["treated_as_trading_pnl"] is False
    assert adjustment["treated_as_deposit"] is False

    report = PerformanceAuditor().audit(executor, now=NOW)
    assert report["status"] == "COMPLETE"
    assert report["data_integrity"]["passed"] is True
    assert report["summary"]["starting_balance_usd"] == 2000.0
    assert report["summary"]["realized_pnl_usd"] == pytest.approx(realized)
    assert report["summary"]["baseline_adjustment_count"] == 1
    assert report["summary"]["net_baseline_adjustment_usd"] == 1000.0
    assert len(report["baseline_adjustments"]) == 1


def test_baseline_adjustment_flagged_as_pnl_fails_integrity():
    executor = PaperTradeExecutor(starting_balance_usd=1000.0)
    executor.reconcile_starting_balance(2000.0, now=NOW)
    executor.baseline_adjustments[0]["treated_as_trading_pnl"] = True

    report = PerformanceAuditor().audit(executor, now=NOW)
    assert report["status"] == "INTEGRITY_FAILED"
    assert any(
        "must not be treated as trading P&L" in error
        for error in report["data_integrity"]["errors"]
    )
