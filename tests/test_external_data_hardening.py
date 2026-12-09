import pytest

from agents.market_analyst import MarketAnalystAgent, MarketAnalystError


def valid_market_data():
    return {
        "token_address": "TOKEN123",
        "token_symbol": "TEST",
        "price_usd": 0.25,
        "liquidity_usd": 50000,
        "volume_24h_usd": 10000,
        "source": "DexScreener",
        "received_at": "2026-12-06T00:00:00+00:00",
        "source_observed_at": None,
        "source_timestamp_available": False,
    }


def test_market_analyst_preserves_data_provenance():
    result = MarketAnalystAgent().analyze(valid_market_data())

    assert result["source"] == "DexScreener"
    assert result["received_at"] == "2026-12-06T00:00:00+00:00"
    assert result["source_observed_at"] is None
    assert result["source_timestamp_available"] is False
    assert result["trading_authorized"] is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("price_usd", True),
        ("liquidity_usd", False),
        ("volume_24h_usd", float("nan")),
        ("volume_24h_usd", float("inf")),
        ("price_usd", -1),
    ],
)
def test_market_analyst_rejects_invalid_numeric_values(field, value):
    data = valid_market_data()
    data[field] = value

    with pytest.raises(MarketAnalystError):
        MarketAnalystAgent().analyze(data)


@pytest.mark.parametrize(
    "timestamp",
    [
        "not-a-date",
        "2026-12-06T00:00:00",
        123456,
    ],
)
def test_market_analyst_rejects_invalid_received_timestamp(timestamp):
    data = valid_market_data()
    data["received_at"] = timestamp

    with pytest.raises(MarketAnalystError):
        MarketAnalystAgent().analyze(data)
