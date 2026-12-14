from datetime import datetime, timedelta, timezone

import pytest

from agents.trade_executor import (
    PaperTradeExecutor,
    TradeExecutorConfig,
    TradeExecutorError,
)


NOW = datetime.now(timezone.utc)


def make_approval(**overrides):
    risk = {
        "decision": "APPROVE",
        "approved": True,
        "execution_authorized": False,
        "token_address": "ExampleTokenAddress",
        "position": {
            "notional_usd": 100,
            "reference_entry_price_usd": 1.0,
        },
    }
    risk.update(overrides)
    return risk


def make_market(**overrides):
    market = {
        "chain": "solana",
        "token_address": "ExampleTokenAddress",
        "price_usd": 1.0,
        "slippage_pct": 1.0,
        "fee_pct": 0.1,
        "network_fee_usd": 0.01,
        "token_decimals": 6,
        "observed_at": NOW,
    }
    market.update(overrides)
    return market


def make_executor(balance=1000, config=None):
    return PaperTradeExecutor(
        starting_balance_usd=balance,
        config=config,
    )


def open_position(executor=None, market=None, approval=None, key="entry-1"):
    executor = executor or make_executor()
    result = executor.execute_entry(
        risk_approval=approval or make_approval(),
        market_snapshot=market or make_market(),
        idempotency_key=key,
        now=NOW,
    )
    return executor, result


def test_valid_risk_approval_creates_paper_position():
    executor, result = open_position()

    assert result["status"] == "FILLED"
    assert result["mode"] == "paper"
    assert result["live_execution_enabled"] is False
    assert result["position"]["status"] == "OPEN"
    assert executor.get_portfolio()["open_position_count"] == 1


def test_executor_never_enables_live_execution():
    executor = make_executor()

    assert executor.MODE == "paper"
    assert executor.LIVE_EXECUTION_ENABLED is False
    assert executor.get_portfolio()["live_execution_enabled"] is False


def test_rejects_missing_risk_approval():
    executor = make_executor()

    with pytest.raises(TradeExecutorError):
        executor.execute_entry(
            {"decision": "REJECT", "approved": False},
            make_market(),
            "entry-1",
            NOW,
        )


def test_rejects_invalid_execution_authorization_state():
    executor = make_executor()

    with pytest.raises(TradeExecutorError):
        executor.execute_entry(
            make_approval(execution_authorized=True),
            make_market(),
            "entry-1",
            NOW,
        )


def test_rejects_stale_quote():
    executor = make_executor()
    market = make_market(
        observed_at=NOW - timedelta(minutes=1)
    )

    with pytest.raises(TradeExecutorError, match="stale"):
        executor.execute_entry(
            make_approval(), market, "entry-1", NOW
        )


def test_rejects_future_quote():
    executor = make_executor()
    market = make_market(
        observed_at=NOW + timedelta(minutes=1)
    )

    with pytest.raises(TradeExecutorError, match="future"):
        executor.execute_entry(
            make_approval(), market, "entry-1", NOW
        )


def test_rejects_excessive_slippage():
    executor = make_executor()
    market = make_market(slippage_pct=5)

    with pytest.raises(TradeExecutorError, match="slippage"):
        executor.execute_entry(
            make_approval(), market, "entry-1", NOW
        )


def test_rejects_price_drift_after_risk_approval():
    executor = make_executor()
    market = make_market(price_usd=1.05)

    with pytest.raises(TradeExecutorError, match="moved"):
        executor.execute_entry(
            make_approval(), market, "entry-1", NOW
        )


def test_rejects_token_mismatch():
    executor = make_executor()
    market = make_market(token_address="DifferentToken")

    with pytest.raises(TradeExecutorError, match="does not match"):
        executor.execute_entry(
            make_approval(), market, "entry-1", NOW
        )


def test_rejects_non_solana_market():
    executor = make_executor()
    market = make_market(chain="ethereum")

    with pytest.raises(TradeExecutorError, match="Solana"):
        executor.execute_entry(
            make_approval(), market, "entry-1", NOW
        )


def test_buy_fill_applies_adverse_slippage():
    _, result = open_position()

    assert result["order"]["fill_price_usd"] == pytest.approx(1.01)


def test_entry_deducts_fees_and_network_cost():
    executor, result = open_position()

    order = result["order"]

    assert order["trading_fee_usd"] > 0
    assert order["network_fee_usd"] == pytest.approx(0.01)
    assert result["cash_balance_usd"] < 900


def test_entry_quantity_uses_integer_base_units():
    _, result = open_position()

    order = result["order"]

    assert isinstance(order["quantity_base_units"], int)
    assert order["quantity_base_units"] > 0


def test_duplicate_entry_is_idempotent():
    executor = make_executor()
    approval = make_approval()
    market = make_market()

    first = executor.execute_entry(
        approval, market, "same-entry", NOW
    )
    second = executor.execute_entry(
        approval, market, "same-entry", NOW
    )

    assert first == second
    assert executor.get_portfolio()["open_position_count"] == 1
    assert executor.get_portfolio()["order_count"] == 1


def test_idempotency_key_cannot_be_reused_for_different_order():
    executor = make_executor()

    executor.execute_entry(
        make_approval(),
        make_market(),
        "same-entry",
        NOW,
    )

    with pytest.raises(TradeExecutorError, match="different request"):
        executor.execute_entry(
            make_approval(position={
                "notional_usd": 200,
                "reference_entry_price_usd": 1.0,
            }),
            make_market(),
            "same-entry",
            NOW,
        )


def test_insufficient_paper_balance_rejects_entry():
    executor = make_executor(balance=50)

    with pytest.raises(TradeExecutorError, match="Insufficient"):
        executor.execute_entry(
            make_approval(),
            make_market(),
            "entry-1",
            NOW,
        )


def test_invalid_idempotency_key_is_rejected():
    executor = make_executor()

    with pytest.raises(TradeExecutorError):
        executor.execute_entry(
            make_approval(),
            make_market(),
            "",
            NOW,
        )


def test_invalid_token_decimals_are_rejected():
    executor = make_executor()
    market = make_market(token_decimals=30)

    with pytest.raises(TradeExecutorError, match="decimals"):
        executor.execute_entry(
            make_approval(), market, "entry-1", NOW
        )


def test_invalid_non_finite_price_is_rejected():
    executor = make_executor()
    market = make_market(price_usd=float("nan"))

    with pytest.raises(TradeExecutorError, match="Non-finite"):
        executor.execute_entry(
            make_approval(), market, "entry-1", NOW
        )


def test_close_position_creates_sell_order_and_realized_pnl():
    executor, entry = open_position()

    exit_market = make_market(
        price_usd=1.10,
        observed_at=NOW,
    )

    closed = executor.close_position(
        position_id=entry["position"]["position_id"],
        market_snapshot=exit_market,
        idempotency_key="exit-1",
        now=NOW,
    )

    assert closed["status"] == "FILLED"
    assert closed["order"]["side"] == "SELL"
    assert closed["position"]["status"] == "CLOSED"
    assert isinstance(closed["order"]["realized_pnl_usd"], float)
    assert executor.get_portfolio()["open_position_count"] == 0


def test_entry_and_close_orders_link_originating_and_closing_cycle_ids():
    executor = make_executor()
    entry = executor.execute_entry(
        make_approval(), make_market(), "entry-cycle-linked", NOW,
        cycle_id="cycle-entry",
    )
    closed = executor.close_position(
        entry["position"]["position_id"], make_market(price_usd=1.1),
        "exit-cycle-linked", NOW, cycle_id="cycle-exit",
    )

    assert entry["order"]["cycle_id"] == "cycle-entry"
    assert entry["position"]["cycle_id"] == "cycle-entry"
    assert closed["order"]["cycle_id"] == "cycle-exit"
    assert closed["order"]["originating_cycle_id"] == "cycle-entry"
    assert closed["position"]["closed_by_cycle_id"] == "cycle-exit"


def test_close_uses_adverse_slippage_for_sell():
    executor, entry = open_position()

    closed = executor.close_position(
        entry["position"]["position_id"],
        make_market(price_usd=1.10, slippage_pct=1),
        "exit-1",
        NOW,
    )

    assert closed["order"]["fill_price_usd"] == pytest.approx(1.089)


def test_cannot_close_same_position_twice():
    executor, entry = open_position()

    executor.close_position(
        entry["position"]["position_id"],
        make_market(price_usd=1.10),
        "exit-1",
        NOW,
    )

    with pytest.raises(TradeExecutorError, match="not open"):
        executor.close_position(
            entry["position"]["position_id"],
            make_market(price_usd=1.10),
            "exit-2",
            NOW,
        )


def test_duplicate_close_request_is_idempotent():
    executor, entry = open_position()
    position_id = entry["position"]["position_id"]
    market = make_market(price_usd=1.10)

    first = executor.close_position(
        position_id, market, "same-exit", NOW
    )
    second = executor.close_position(
        position_id, market, "same-exit", NOW
    )

    assert first == second
    assert executor.get_portfolio()["order_count"] == 2


def test_close_quote_must_match_open_position_token():
    executor, entry = open_position()

    with pytest.raises(TradeExecutorError, match="does not match"):
        executor.close_position(
            entry["position"]["position_id"],
            make_market(token_address="DifferentToken"),
            "exit-1",
            NOW,
        )


def test_trade_history_records_entry_and_exit():
    executor, entry = open_position()

    executor.close_position(
        entry["position"]["position_id"],
        make_market(price_usd=1.10),
        "exit-1",
        NOW,
    )

    history = executor.get_trade_history()

    assert len(history) == 2
    assert history[0]["side"] == "BUY"
    assert history[1]["side"] == "SELL"


def test_starting_balance_must_be_positive():
    with pytest.raises(TradeExecutorError):
        make_executor(balance=0)


def test_invalid_executor_config_is_rejected():
    with pytest.raises(TradeExecutorError):
        TradeExecutorConfig(max_quote_age_seconds=0)


def test_portfolio_reports_cash_and_position_count():
    executor, _ = open_position()

    portfolio = executor.get_portfolio()

    assert portfolio["starting_balance_usd"] == 1000
    assert portfolio["cash_balance_usd"] < 1000
    assert portfolio["open_position_count"] == 1
    assert portfolio["order_count"] == 1
