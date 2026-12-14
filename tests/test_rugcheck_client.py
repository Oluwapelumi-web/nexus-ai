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
                "mint": MINT,
                "lpLockedPct": 100,
                "risks": [],
                "score": 0,
                "createdAt": "2026-12-09T12:00:00Z",
            }

    monkeypatch.setattr(
        "market_data.rugcheck_client.httpx.get",
        lambda *args, **kwargs: Response(),
    )

    result = RugCheckClient().get_token_report_summary(MINT)

    assert result["source"] == "RugCheck"
    assert result["provider"] == "api.rugcheck.xyz"
    assert result["mint_address"] == MINT
    assert result["fetched_at"]
    assert result["retrieved_at"] == result["fetched_at"]
    assert result["report_timestamp"] == "2026-12-09T12:00:00Z"
    assert result["report"]["lpLockedPct"] == 100


def test_requests_identity_verifiable_full_report(monkeypatch):
    requested = {}

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"mint": MINT, "risks": []}

    def fake_get(url, **kwargs):
        requested["url"] = url
        return Response()

    monkeypatch.setattr("market_data.rugcheck_client.httpx.get", fake_get)

    RugCheckClient().get_token_report_summary(MINT)

    assert requested["url"].endswith(f"/tokens/{MINT}/report")


@pytest.mark.parametrize("report", [{"risks": []}, {"mint": "DifferentMint"}])
def test_rejects_report_without_matching_mint(report, monkeypatch):
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return report

    monkeypatch.setattr(
        "market_data.rugcheck_client.httpx.get",
        lambda *args, **kwargs: Response(),
    )

    with pytest.raises(RugCheckAPIError, match="requested mint"):
        RugCheckClient().get_token_report_summary(MINT)


@pytest.mark.parametrize("report", [{"mint": MINT, "risks": {}}, {"mint": MINT, "score": float("nan")}])
def test_rejects_malformed_report_fields(report, monkeypatch):
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return report

    monkeypatch.setattr(
        "market_data.rugcheck_client.httpx.get",
        lambda *args, **kwargs: Response(),
    )

    with pytest.raises(RugCheckAPIError):
        RugCheckClient().get_token_report_summary(MINT)


def test_http_failure_is_not_silently_accepted(monkeypatch):
    def fail(*args, **kwargs):
        raise httpx.ConnectError("network unavailable")

    monkeypatch.setattr(
        "market_data.rugcheck_client.httpx.get",
        fail,
    )

    with pytest.raises(RugCheckAPIError):
        RugCheckClient().get_token_report_summary(MINT)
