import pytest

from agents.token_discovery import TokenDiscoveryAgent, TokenDiscoveryError


def valid_pair():
    return {
        "chainId": "solana",
        "dexId": "raydium",
        "pairAddress": "PAIR123",
        "baseToken": {
            "address": "TOKEN123",
            "name": "Example Token",
            "symbol": "EXAMPLE",
        },
        "quoteToken": {
            "address": "USDC123",
            "symbol": "USDC",
        },
        "priceUsd": "0.25",
        "liquidity": {"usd": 50000},
        "volume": {"h24": 10000},
        "marketCap": 250000,
        "pairCreatedAt": 1700000000000,
        "url": "https://dexscreener.com/solana/PAIR123",
        "priceChange": {"h1": 8.5, "h6": 15.0, "h24": 40.0},
        "txns": {
            "h1": {"buys": 120, "sells": 60},
            "h24": {"buys": 500, "sells": 300},
        },
    }


def test_validate_pair_accepts_valid_solana_pair():
    assert TokenDiscoveryAgent.validate_pair(valid_pair())


def test_validate_pair_rejects_wrong_chain():
    pair = valid_pair()
    pair["chainId"] = "ethereum"
    assert not TokenDiscoveryAgent.validate_pair(pair)


def test_validate_pair_rejects_missing_liquidity():
    pair = valid_pair()
    pair.pop("liquidity")
    assert not TokenDiscoveryAgent.validate_pair(pair)


@pytest.mark.parametrize("price", [0, -1, "bad", True, float("nan"), float("inf")])
def test_validate_pair_rejects_invalid_price(price):
    pair = valid_pair()
    pair["priceUsd"] = price
    assert not TokenDiscoveryAgent.validate_pair(pair)


@pytest.mark.parametrize("liquidity", [-1, "bad", True, float("nan"), float("inf")])
def test_validate_pair_rejects_invalid_liquidity(liquidity):
    pair = valid_pair()
    pair["liquidity"]["usd"] = liquidity
    assert not TokenDiscoveryAgent.validate_pair(pair)


def test_normalize_pair_converts_numeric_market_values():
    result = TokenDiscoveryAgent.normalize_pair(valid_pair())

    assert result["chain"] == "solana"
    assert result["token_symbol"] == "EXAMPLE"
    assert result["quote_symbol"] == "USDC"
    assert result["price_usd"] == 0.25
    assert result["liquidity_usd"] == 50000.0
    assert result["volume_24h_usd"] == 10000.0
    assert result["price_change_1h_pct"] == 8.5
    assert result["buys_1h"] == 120
    assert result["sells_24h"] == 300
    assert result["discovery_status"] == "requires_risk_assessment"


def test_normalized_data_distinguishes_ingestion_from_source_time():
    result = TokenDiscoveryAgent.normalize_pair(valid_pair())

    assert result["source"] == "DexScreener"
    assert result["received_at"]
    assert result["source_observed_at"] is None
    assert result["source_timestamp_available"] is False
    assert result["source_payload"]["pairAddress"] == "PAIR123"


def test_normalize_rejects_invalid_pair():
    with pytest.raises(TokenDiscoveryError):
        TokenDiscoveryAgent.normalize_pair({"chainId": "ethereum"})


def test_missing_optional_volume_remains_missing():
    pair = valid_pair()
    pair.pop("volume")
    result = TokenDiscoveryAgent.normalize_pair(pair)
    assert result["volume_24h_usd"] is None


def test_invalid_optional_momentum_is_not_fabricated():
    pair = valid_pair()
    pair["priceChange"]["h1"] = "not-a-number"
    result = TokenDiscoveryAgent.normalize_pair(pair)
    assert result["price_change_1h_pct"] is None


def test_agent_initializes_default_timeout():
    assert TokenDiscoveryAgent().timeout == 15.0


def test_agent_accepts_custom_timeout():
    assert TokenDiscoveryAgent(timeout=5.0).timeout == 5.0


def test_agent_rejects_invalid_timeout():
    with pytest.raises(ValueError):
        TokenDiscoveryAgent(timeout=float("inf"))


def test_empty_address_list_does_not_make_request(monkeypatch):
    agent = TokenDiscoveryAgent()
    monkeypatch.setattr(
        agent, "_get",
        lambda endpoint: pytest.fail("Unexpected network request"),
    )
    assert agent.get_token_pairs([]) == []
