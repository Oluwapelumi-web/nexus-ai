from datetime import datetime, timezone

import pytest

from agents.arbitrage_engine import (
ArbitrageEngine,
ArbitrageEngineError,
)

TOKEN = "TokenAddress123"
QUOTE = "QuoteAddress456"

def make_market(
    pair_address,
    price,
    liquidity=100_000,
    token_address=TOKEN,
    quote_address=QUOTE,
    observed_at=None,
    ):
    return {
        "token_address": token_address,
        "quote_address": quote_address,
        "pair_address": pair_address,
        "price_usd": price,
        "liquidity_usd": liquidity,
        "observed_at": observed_at or datetime.now(timezone.utc),
    }

@pytest.fixture
def engine():
    return ArbitrageEngine()

def test_profitable_opportunity(engine):
    buy = make_market("PoolA", 1.00)
    sell = make_market("PoolB", 1.10)
    
    result = engine.analyze(
        buy, sell,
        notional_usd=100,
        buy_fee_rate=0.001,
        sell_fee_rate=0.001,
        buy_slippage_rate=0.001,
        sell_slippage_rate=0.001,
        network_cost_usd=0.10,
    )
    
    assert result["opportunity_status"] == "positive_estimate"
    assert result["estimated_net_profit_usd"] > 0
    assert result["trading_authorized"] is False
    assert result["requires_risk_assessment"] is True
def test_unprofitable_after_costs(engine):
    buy = make_market("PoolA", 1.00)
    sell = make_market("PoolB", 1.01)
    
    result = engine.analyze(
        buy, sell,
        notional_usd=100,
        buy_fee_rate=0.01,
        sell_fee_rate=0.01,
        buy_slippage_rate=0.01,
        sell_slippage_rate=0.01,
        network_cost_usd=1.0,
    )
    
    assert result["opportunity_status"] == "unprofitable_estimate"
    assert result["estimated_net_profit_usd"] < 0
def test_rejects_different_tokens(engine):
    buy = make_market("PoolA", 1.00)
    sell = make_market("PoolB", 1.10, token_address="DifferentToken")
    
    with pytest.raises(ArbitrageEngineError):
        engine.analyze(
            buy, sell, 100, 0, 0, 0, 0, 0
        )
def test_rejects_different_quote_tokens(engine):
    buy = make_market("PoolA", 1.00)
    sell = make_market("PoolB", 1.10, quote_address="DifferentQuote")
    
    with pytest.raises(ArbitrageEngineError):
        engine.analyze(
            buy, sell, 100, 0, 0, 0, 0, 0
        )
def test_rejects_same_pool(engine):
    buy = make_market("PoolA", 1.00)
    sell = make_market("PoolA", 1.10)
    
    with pytest.raises(ArbitrageEngineError):
        engine.analyze(
            buy, sell, 100, 0, 0, 0, 0, 0
        )
def test_rejects_zero_price(engine):
    buy = make_market("PoolA", 0)
    sell = make_market("PoolB", 1.10)
    
    with pytest.raises(ArbitrageEngineError):
        engine.analyze(
            buy, sell, 100, 0, 0, 0, 0, 0
        )
def test_rejects_insufficient_liquidity(engine):
    buy = make_market("PoolA", 1.00, liquidity=500)
    sell = make_market("PoolB", 1.10, liquidity=100_000)
    
    with pytest.raises(ArbitrageEngineError):
        engine.analyze(
            buy, sell, 100, 0, 0, 0, 0, 0,
            minimum_liquidity_usd=1000,
        )
def test_rejects_stale_market_data(engine):
    from datetime import timedelta
    
    old_time = datetime.now(timezone.utc) - timedelta(seconds=60)
    
    buy = make_market("PoolA", 1.00, observed_at=old_time)
    sell = make_market("PoolB", 1.10)
    
    with pytest.raises(ArbitrageEngineError):
        engine.analyze(
            buy, sell, 100, 0, 0, 0, 0, 0
        )