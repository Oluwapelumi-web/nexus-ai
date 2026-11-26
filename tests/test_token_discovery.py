from agents.token_discovery import TokenDiscoveryAgent

def test_validate_pair_accepts_valid_solana_pair():
    pair = {
    "chainId": "solana",
    "baseToken": {
    "address": "TOKEN123",
    "name": "Example Token",
    "symbol": "EXAMPLE",
    },
    "quoteToken": {
    "address": "USDC123",
    "symbol": "USDC",
    },
    "liquidity": {
    "usd": 50000,
    },
    }

    assert TokenDiscoveryAgent.validate_pair(pair) is True
def test_validate_pair_rejects_wrong_chain():
    pair = {
    "chainId": "ethereum",
    "baseToken": {
    "address": "TOKEN123",
    "symbol": "EXAMPLE",
    },
    "quoteToken": {
    "address": "USDC123",
    "symbol": "USDC",
    },
    "liquidity": {
    "usd": 50000,
    },
    }

    assert TokenDiscoveryAgent.validate_pair(pair) is False
def test_validate_pair_rejects_missing_liquidity():
    pair = {
    "chainId": "solana",
    "baseToken": {
    "address": "TOKEN123",
    "symbol": "EXAMPLE",
    },
    "quoteToken": {
    "address": "USDC123",
    "symbol": "USDC",
    },
    }

    assert TokenDiscoveryAgent.validate_pair(pair) is False
def test_normalize_pair_returns_expected_fields():
    pair = {
    "chainId": "solana",
    "dexId": "raydium",
    "pairAddress": "PAIR123",
    "baseToken": {
    "address": "TOKEN123",
    "name": "Example Token",
    "symbol": "EXAMPLE",
    },
    "quoteToken": {
    "symbol": "USDC",
    },
    "priceUsd": "0.25",
    "liquidity": {
    "usd": 50000,
    },
    "volume": {
    "h24": 10000,
    },
    "marketCap": 250000,
    "pairCreatedAt": 1700000000000,
    "url": "https://dexscreener.com/solana/PAIR123",
    }

    result = TokenDiscoveryAgent.normalize_pair(pair)

    assert result["chain"] == "solana"
    assert result["token_symbol"] == "EXAMPLE"
    assert result["quote_symbol"] == "USDC"
    assert result["price_usd"] == "0.25"
    assert result["liquidity_usd"] == 50000
    assert result["volume_24h_usd"] == 10000
    assert result["discovery_status"] == "requires_risk_assessment"

def test_agent_initializes_default_timeout():
    agent = TokenDiscoveryAgent()
    assert agent.timeout == 15.0


def test_agent_accepts_custom_timeout():
    agent = TokenDiscoveryAgent(timeout=5.0)
    assert agent.timeout == 5.0

def test_normalize_pair_includes_quote_address():
    pair = {
    "chainId": "solana",
    "baseToken": {
    "address": "TOKEN123",
    "symbol": "EXAMPLE",
    },
    "quoteToken": {
    "address": "USDC_ADDRESS",
    "symbol": "USDC",
    },
    "liquidity": {"usd": 50000},
    }

    result = TokenDiscoveryAgent.normalize_pair(pair)

    assert result["quote_address"] == "USDC_ADDRESS"
