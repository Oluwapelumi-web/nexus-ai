from unittest.mock import Mock, patch

import pytest

from agents.wallet_intelligence import (
    WalletIntelligenceAgent,
    WalletIntelligenceError,
)


def test_valid_solana_address():
    assert WalletIntelligenceAgent.is_valid_address(
        "11111111111111111111111111111111"
    )


def test_invalid_solana_address():
    assert not WalletIntelligenceAgent.is_valid_address(
        "not-a-valid-wallet"
    )


def test_rejects_invalid_wallet():
    agent = WalletIntelligenceAgent()

    with pytest.raises(WalletIntelligenceError):
        agent.get_transaction_signatures("invalid-wallet")


@patch("agents.wallet_intelligence.httpx.post")
def test_retrieves_transaction_signatures(mock_post):
    mock_response = Mock()
    mock_response.json.return_value = {
        "jsonrpc": "2.0",
        "result": [
            {
                "signature": "sample-signature",
                "slot": 12345,
                "err": None,
            }
        ],
    }
    mock_post.return_value = mock_response

    agent = WalletIntelligenceAgent()

    result = agent.get_transaction_signatures(
        "11111111111111111111111111111111"
    )

    assert len(result) == 1
    assert result[0]["signature"] == "sample-signature"
    mock_post.assert_called_once()


def test_rejects_invalid_limit():
    agent = WalletIntelligenceAgent()

    with pytest.raises(WalletIntelligenceError):
        agent.get_transaction_signatures(
            "11111111111111111111111111111111",
            limit=0,
        )
