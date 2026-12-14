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


def test_intelligence_discovery_limits_provider_fanout_and_reports_truncation(monkeypatch):
    agent = TokenDiscoveryAgent(max_tokens=2)
    requested = []
    monkeypatch.setattr(agent, "get_latest_solana_profiles", lambda: [
        {"tokenAddress": "MintA"},
        {"tokenAddress": "MintB"},
        {"tokenAddress": "MintC"},
    ])
    def get_pairs(addresses):
        requested.extend(addresses)
        result = []
        for address in addresses:
            pair = valid_pair()
            pair["baseToken"]["address"] = address
            pair["pairAddress"] = f"POOL-{address}"
            result.append({**pair, "_requested_token_address": address})
        return result
    monkeypatch.setattr(agent, "get_token_pairs", get_pairs)

    results = agent.discover()
    assert requested == ["MintA", "MintB"]
    assert results[0]["discovery_scope"] == {
        "profile_count": 3,
        "requested_token_count": 2,
        "request_limit": 2,
        "truncated": True,
        "token_pair_failures": {},
    }


def test_discovery_retains_successful_mints_when_another_pool_request_fails(monkeypatch):
    agent = TokenDiscoveryAgent()
    monkeypatch.setattr(agent, "get_latest_solana_profiles", lambda: [
        {"tokenAddress": "GoodMint"}, {"tokenAddress": "UnavailableMint"},
    ])

    def get_pairs(addresses):
        if addresses == ["UnavailableMint"]:
            raise TokenDiscoveryError("provider unavailable")
        pair = valid_pair()
        pair["baseToken"]["address"] = "GoodMint"
        pair["pairAddress"] = "GOOD_POOL"
        return [{**pair, "_requested_token_address": "GoodMint"}]

    monkeypatch.setattr(agent, "get_token_pairs", get_pairs)
    results = agent.discover()

    assert [item["token_address"] for item in results] == [
        "GoodMint", "UnavailableMint",
    ]
    assert results[0]["pool_inventory"]["pools"][0]["pair_address"] == "GOOD_POOL"
    assert results[0]["pool_inventory"]["pools"]
    assert results[1]["pool_inventory"]["pools"] == []
    assert results[1]["discovery_status"] == "PARTIAL"
    assert results[1]["discovery_scope"]["token_pair_failures"]["UnavailableMint"]["status"] == "UNAVAILABLE"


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


def test_token_pair_endpoint_collects_indexed_pools_for_each_mint(monkeypatch):
    agent = TokenDiscoveryAgent()
    requested = []

    def get(endpoint):
        requested.append(endpoint)
        return [valid_pair()]

    monkeypatch.setattr(agent, "_get", get)
    result = agent.get_token_pairs(["MintA", "MintB"])

    assert requested == [
        "/token-pairs/v1/solana/MintA",
        "/token-pairs/v1/solana/MintB",
    ]
    assert [item["_requested_token_address"] for item in result] == [
        "MintA", "MintB"
    ]


def test_token_pair_endpoint_accepts_empty_inventory(monkeypatch):
    agent = TokenDiscoveryAgent()
    monkeypatch.setattr(agent, "_get", lambda endpoint: [])
    assert agent.get_token_pairs(["MintA"]) == []


@pytest.mark.parametrize("body", [{"pairs": []}, [None]])
def test_token_pair_endpoint_rejects_malformed_response(monkeypatch, body):
    agent = TokenDiscoveryAgent()
    monkeypatch.setattr(agent, "_get", lambda endpoint: body)
    with pytest.raises(TokenDiscoveryError, match="response"):
        agent.get_token_pairs(["MintA"])


def test_token_pair_request_failure_uses_discovery_error(monkeypatch):
    agent = TokenDiscoveryAgent()

    def failed(*args, **kwargs):
        import httpx
        raise httpx.ConnectError("unavailable")

    monkeypatch.setattr("agents.token_discovery.httpx.get", failed)
    with pytest.raises(TokenDiscoveryError, match="request failed"):
        agent.get_token_pairs(["MintA"])


def test_discovery_matches_base_and_quote_sides_and_keeps_all_pools(monkeypatch):
    agent = TokenDiscoveryAgent()
    quote_pair = valid_pair()
    quote_pair["pairAddress"] = "QUOTE_POOL"
    quote_pair["baseToken"]["address"] = "OtherBase"
    quote_pair["quoteToken"]["address"] = "MintA"
    quote_pair["priceUsd"] = "2.5"  # Base price; not MintA's USD price.
    base_pair = valid_pair()
    base_pair["pairAddress"] = "BASE_POOL"
    base_pair["baseToken"]["address"] = "MintA"
    base_pair["quoteToken"]["address"] = "USDC123"

    monkeypatch.setattr(
        agent,
        "get_latest_solana_profiles",
        lambda: [{"tokenAddress": "MintA"}],
    )
    monkeypatch.setattr(
        agent,
        "get_token_pairs",
        lambda addresses: [
            {**base_pair, "_requested_token_address": "MintA"},
            {**quote_pair, "_requested_token_address": "MintA"},
        ],
    )

    result = agent.discover()
    assert len(result) == 1
    inventory = result[0]["pool_inventory"]
    assert inventory["coverage"] == "dexscreener_indexed_pools_only"
    assert inventory["coverage_complete"] is False
    assert {pool["pair_address"] for pool in inventory["pools"]} == {
        "BASE_POOL", "QUOTE_POOL"
    }
    by_address = {pool["pair_address"]: pool for pool in inventory["pools"]}
    assert by_address["QUOTE_POOL"]["token_side"] == "quote"
    assert by_address["QUOTE_POOL"]["price_usd"] is None
    assert by_address["QUOTE_POOL"]["base_price_usd"] == 2.5
    assert by_address["BASE_POOL"]["token_side"] == "base"
    assert by_address["QUOTE_POOL"]["source_payload"]["pairAddress"] == "QUOTE_POOL"
