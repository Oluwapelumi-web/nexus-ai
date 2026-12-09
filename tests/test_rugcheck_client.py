import pytest
import httpx

from market_data.rugcheck_client import (
    RugCheckAPIError,
    RugCheckClient,
)


MINT = "So11111111111111111111111111111111111111112"


def test_rejects_invalid_mint_address():
    client = RugCheckClient()

    with pytest.raises(RugCheckAPIError):
        client.get_token_report_summary("not-a-mint")


def test_returns_report_with_source_and_timestamp(monkeypatch):
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "lpLockedPct": 100,
                "risks": [],
                "score": 0,
            }

    monkeypatch.setattr(
        "market_data.rugcheck_client.httpx.get",
        lambda *args, **kwargs: Response(),
    )

    result = RugCheckClient().get_token_report_summary(MINT)

    assert result["source"] == "RugCheck"
    assert result["mint_address"] == MINT
    assert result["fetched_at"]
    assert result["report"]["lpLockedPct"] == 100


def test_http_failure_is_not_silently_accepted(monkeypatch):
    def fail(*args, **kwargs):
        raise httpx.ConnectError("network unavailable")

    monkeypatch.setattr(
        "market_data.rugcheck_client.httpx.get",
        fail,
    )

    with pytest.raises(RugCheckAPIError):
        RugCheckClient().get_token_report_summary(MINT)
