import pytest

from agents.strategy_lab import (
    StrategyConfig,
    StrategyLab,
    StrategyLabError,
)


def make_token(**overrides):
    token = {
        "chain": "solana",
        "token_address": "ExampleTokenAddress",
        "token_symbol": "EXAMPLE",
        "price_usd": "0.01",
        "liquidity_usd": 50000,
        "volume_24h_usd": 30000,
        "price_change_1h_pct": 8,
        "price_change_6h_pct": 15,
        "price_change_24h_pct": 40,
        "buys_1h": 120,
        "sells_1h": 60,
    }
    token.update(overrides)
    return token


def test_qualified_token_becomes_buy_candidate():
    result = StrategyLab().evaluate_token(make_token())

    assert result["signal"] == "BUY_CANDIDATE"
    assert result["trading_authorized"] is False
    assert result["score"] > 0
    assert result["entry_conditions"]["requires_independent_risk_approval"]


def test_low_liquidity_token_is_rejected():
    result = StrategyLab().evaluate_token(
        make_token(liquidity_usd=1000)
    )

    assert result["signal"] == "REJECT"
    assert any("Liquidity" in reason for reason in result["reasons"])


def test_low_volume_token_is_rejected():
    result = StrategyLab().evaluate_token(
        make_token(volume_24h_usd=100)
    )

    assert result["signal"] == "REJECT"


def test_weak_momentum_is_watch_not_buy_candidate():
    result = StrategyLab().evaluate_token(
        make_token(price_change_1h_pct=-2)
    )

    assert result["signal"] == "WATCH"
    assert result["trading_authorized"] is False


def test_insufficient_momentum_data_cannot_create_buy_candidate():
    result = StrategyLab().evaluate_token(
        make_token(
            price_change_1h_pct=None,
            price_change_6h_pct=None,
            buys_1h=None,
            sells_1h=None,
        )
    )

    assert result["signal"] == "WATCH"
    assert result["warnings"]


def test_excessive_daily_price_increase_is_rejected():
    result = StrategyLab().evaluate_token(
        make_token(price_change_24h_pct=180)
    )

    assert result["signal"] == "REJECT"


def test_buy_pressure_must_exceed_sell_pressure():
    result = StrategyLab().evaluate_token(
        make_token(buys_1h=50, sells_1h=50)
    )

    assert result["signal"] == "WATCH"


def test_minimum_buy_count_is_required():
    result = StrategyLab().evaluate_token(
        make_token(buys_1h=2, sells_1h=1)
    )

    assert result["signal"] == "WATCH"


def test_non_solana_token_is_rejected_by_validation():
    with pytest.raises(StrategyLabError):
        StrategyLab().evaluate_token(
            make_token(chain="ethereum")
        )


def test_invalid_price_is_rejected():
    with pytest.raises(StrategyLabError):
        StrategyLab().evaluate_token(
            make_token(price_usd=0)
        )


def test_non_finite_market_data_is_rejected():
    with pytest.raises(StrategyLabError):
        StrategyLab().evaluate_token(
            make_token(liquidity_usd=float("nan"))
        )


def test_invalid_transaction_count_is_rejected():
    with pytest.raises(StrategyLabError):
        StrategyLab().evaluate_token(
            make_token(buys_1h=-5)
        )


def test_universe_is_sorted_by_signal_priority_and_score():
    lab = StrategyLab()

    tokens = [
        make_token(
            token_address="watch-token",
            token_symbol="WATCH",
            price_change_1h_pct=-2,
        ),
        make_token(
            token_address="candidate-token",
            token_symbol="CANDIDATE",
        ),
        make_token(
            token_address="rejected-token",
            token_symbol="REJECTED",
            liquidity_usd=100,
        ),
    ]

    results = lab.evaluate_universe(tokens)

    assert [item["signal"] for item in results] == [
        "BUY_CANDIDATE",
        "WATCH",
        "REJECT",
    ]


def test_custom_strategy_configuration_is_supported():
    config = StrategyConfig(
        minimum_liquidity_usd=20000,
        minimum_volume_24h_usd=10000,
        stop_loss_pct=8,
        take_profit_pct=20,
    )

    result = StrategyLab(config).evaluate_token(make_token())

    assert result["signal"] == "BUY_CANDIDATE"
    assert result["exit_plan"]["stop_loss_pct"] == 8
    assert result["exit_plan"]["take_profit_pct"] == 20


def test_invalid_strategy_configuration_is_rejected():
    with pytest.raises(StrategyLabError):
        StrategyConfig(
            stop_loss_pct=20,
            take_profit_pct=10,
        )


def test_universe_must_be_a_list():
    with pytest.raises(StrategyLabError):
        StrategyLab().evaluate_universe("not a list")
