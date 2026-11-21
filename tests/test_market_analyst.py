import pytest

from agents.market_analyst import (
    MarketAnalystAgent,
    MarketAnalystError,
    )

@pytest.fixture
def analyst():
    return MarketAnalystAgent()

@pytest.fixture
def sample_market_data():
    return {
    "token_address": "TOKEN123",
    "token_symbol": "EXAMPLE",
    "price_usd": "0.25",
    "liquidity_usd": 50000,
    "volume_24h_usd": 30000,
    }

def test_analyze_returns_expected_fields(analyst, sample_market_data):
    result = analyst.analyze(sample_market_data)
    
    assert result["token_symbol"] == "EXAMPLE"
    assert result["price_usd"] == 0.25
    assert result["market_status"] == "analysis_complete"
    assert result["trading_authorized"] is False
def test_low_liquidity_is_identified(analyst, sample_market_data):
    sample_market_data["liquidity_usd"] = 5000
    
    result = analyst.analyze(sample_market_data)
    
    assert result["liquidity_assessment"] == "low"
def test_high_activity_is_identified(analyst, sample_market_data):
    sample_market_data["volume_24h_usd"] = 60000
    
    result = analyst.analyze(sample_market_data)
    
    assert result["activity_assessment"] == "high"
def test_missing_price_is_rejected(analyst, sample_market_data):
    sample_market_data["price_usd"] = None
    
    with pytest.raises(MarketAnalystError):
        analyst.analyze(sample_market_data)
def test_zero_price_is_rejected(analyst, sample_market_data):
    sample_market_data["price_usd"] = 0
    
    with pytest.raises(MarketAnalystError):
        analyst.analyze(sample_market_data)
def test_zero_liquidity_is_handled(analyst, sample_market_data):
    sample_market_data["liquidity_usd"] = 0
    
    result = analyst.analyze(sample_market_data)
    
    assert result["liquidity_assessment"] == "unavailable"
    assert result["volume_to_liquidity"] is None