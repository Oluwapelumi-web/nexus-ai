from datetime import datetime, timezone

import pytest

from market_data.jupiter_quotes import (
    JupiterPaperQuoteProvider,
    JupiterQuoteError,
    JupiterSwapQuoteClient,
    USDC_MINT,
    WSOL_MINT,
)


TOKEN_MINT = "So11111111111111111111111111111111111111112"


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            import httpx
            raise httpx.HTTPStatusError("failed", request=None, response=None)

    def json(self):
        return self.payload


def payload(input_mint=USDC_MINT, output_mint=TOKEN_MINT, amount=1_000_000,
            out_amount=4_000_000, in_usd=1.0, out_usd=1.0, **overrides):
    result = {
        "inputMint": input_mint, "outputMint": output_mint,
        "inAmount": str(amount), "outAmount": str(out_amount),
        "inUsdValue": in_usd, "outUsdValue": out_usd,
        "priceImpact": 0.2, "slippageBps": 100, "feeBps": 10,
        "signatureFeeLamports": 5000, "prioritizationFeeLamports": 0,
        "rentFeeLamports": 0, "gasless": False, "transaction": None,
        "routePlan": [{"swapInfo": {
            "inputMint": input_mint, "outputMint": output_mint,
            "inAmount": str(amount), "outAmount": str(out_amount), "label": "MockRoute",
        }}],
    }
    result.update(overrides)
    return result


def client_for(responses):
    iterator = iter(responses)
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        next_payload = next(iterator)
        return FakeResponse(next_payload)

    return JupiterSwapQuoteClient(
        api_key="test-key", http_get=get, minimum_request_interval_seconds=0,
    ), calls


def test_jupiter_client_requests_quote_only_and_validates_route_identity():
    client, calls = client_for([payload()])
    result = client.quote_exact_in(USDC_MINT, TOKEN_MINT, 1_000_000)

    assert result["provider"] == "Jupiter Swap API v2"
    assert result["input_amount"] == 1_000_000
    assert result["output_amount"] == 4_000_000
    assert result["route"][0]["label"] == "MockRoute"
    assert calls[0][1]["params"]["inputMint"] == USDC_MINT
    assert calls[0][1]["params"]["amount"] == "1000000"
    assert "taker" not in calls[0][1]["params"]
    assert calls[0][1]["headers"]["x-api-key"] == "test-key"


def test_jupiter_v2_net_output_reconciles_with_declared_platform_fee():
    gross_output = 570_744
    net_output = 570_630
    response = payload(
        input_mint=WSOL_MINT,
        output_mint=USDC_MINT,
        amount=10_000_000,
        out_amount=net_output,
        feeBps=2,
        platformFee={"feeBps": 2},
        routePlan=[{"swapInfo": {
            "inputMint": WSOL_MINT,
            "outputMint": USDC_MINT,
            "inAmount": "10000000",
            "outAmount": str(gross_output),
            "label": "MockRoute",
        }}],
    )
    client, _ = client_for([response])

    result = client.quote_exact_in(WSOL_MINT, USDC_MINT, 10_000_000)

    assert result["output_amount"] == net_output
    assert result["route_output_amount_before_quote_fee"] == gross_output
    assert result["output_amount_fee_adjustment"] == gross_output - net_output
    assert result["fee_bps"] == 2


def test_jupiter_rejects_route_fee_adjustment_above_declared_fee():
    response = payload(
        out_amount=3_000_000,
        feeBps=2,
        routePlan=[{"swapInfo": {
            "inputMint": USDC_MINT,
            "outputMint": TOKEN_MINT,
            "inAmount": "1000000",
            "outAmount": "4000000",
            "label": "MockRoute",
        }}],
    )
    client, _ = client_for([response])

    with pytest.raises(JupiterQuoteError, match="declared quote fee"):
        client.quote_exact_in(USDC_MINT, TOKEN_MINT, 1_000_000)


def test_jupiter_rejects_route_fee_without_matching_platform_fee_metadata():
    response = payload(
        input_mint=WSOL_MINT,
        output_mint=USDC_MINT,
        amount=10_000_000,
        out_amount=570_630,
        feeBps=2,
        platformFee={"feeBps": 1},
        routePlan=[{"swapInfo": {
            "inputMint": WSOL_MINT,
            "outputMint": USDC_MINT,
            "inAmount": "10000000",
            "outAmount": "570744",
            "label": "MockRoute",
        }}],
    )
    client, _ = client_for([response])

    with pytest.raises(JupiterQuoteError, match="does not match"):
        client.quote_exact_in(WSOL_MINT, USDC_MINT, 10_000_000)


def test_missing_jupiter_api_key_blocks_without_network_request():
    calls = []
    client = JupiterSwapQuoteClient(
        http_get=lambda *args, **kwargs: calls.append((args, kwargs)),
        minimum_request_interval_seconds=0,
    )
    with pytest.raises(JupiterQuoteError, match="API key is not configured"):
        client.quote_exact_in(USDC_MINT, WSOL_MINT, 1_000_000)
    assert calls == []


def test_jupiter_percentage_point_price_impact_can_be_negative():
    client, _ = client_for([payload(priceImpact=-0.2)])
    result = client.quote_exact_in(USDC_MINT, TOKEN_MINT, 1_000_000)
    assert result["price_impact_pct"] == -0.2


@pytest.mark.parametrize("changes", [
    {"outputMint": USDC_MINT},
    {"inAmount": "1000001"},
    {"transaction": "unsigned-transaction-data"},
    {"routePlan": []},
    {"routePlan": [{"swapInfo": {
        "inputMint": TOKEN_MINT, "outputMint": USDC_MINT,
        "inAmount": "1000000", "outAmount": "4000000",
    }}]},
    {"priceImpact": "NaN"},
    {"slippageBps": 10001},
    {"outAmount": "0"},
    {"outUsdValue": None},
])
def test_jupiter_client_rejects_mismatched_or_malformed_quotes(changes):
    client, _ = client_for([payload(**changes)])
    with pytest.raises(JupiterQuoteError):
        client.quote_exact_in(USDC_MINT, TOKEN_MINT, 1_000_000)


def test_jupiter_client_reports_http_failures_without_response_payload():
    def failed(*_args, **_kwargs):
        import httpx
        raise httpx.ConnectError("secret-bearing URL is not copied")

    client = JupiterSwapQuoteClient(
        api_key="never-print-this", http_get=failed,
        minimum_request_interval_seconds=0,
    )
    with pytest.raises(JupiterQuoteError) as error:
        client.quote_exact_in(USDC_MINT, TOKEN_MINT, 1)
    assert "never-print-this" not in str(error.value)


def test_expired_jupiter_quote_is_rejected():
    expired = (datetime.now(timezone.utc).replace(microsecond=0).isoformat())
    client, _ = client_for([payload(expireAt=expired)])
    with pytest.raises(JupiterQuoteError, match="expired"):
        client.quote_exact_in(USDC_MINT, TOKEN_MINT, 1_000_000)


def test_paper_quote_provider_requires_verified_mint_decimals_and_limits_impact():
    client, _ = client_for([payload()])
    provider = JupiterPaperQuoteProvider(client, max_price_impact_pct=0.5)
    with pytest.raises(JupiterQuoteError, match="metadata"):
        provider.market_snapshot({"token_address": TOKEN_MINT}, {})

    token = {
        "token_address": TOKEN_MINT,
        "verified_mint_address": TOKEN_MINT,
        "verified_token_decimals": 6,
        "liquidity_usd": 50000,
    }
    market = provider.market_snapshot(token, {})
    assert market["price_usd"] == pytest.approx(0.25)
    assert market["price_impact_pct"] == 0.2
    assert market["source"] == "Jupiter Swap API v2"


def test_execution_quote_uses_exact_approved_amount_and_quotes_network_fees():
    buy = payload(amount=100_000_000, out_amount=400_000_000, in_usd=100, out_usd=100)
    sol = payload(
        input_mint=WSOL_MINT, output_mint=USDC_MINT,
        amount=1_000_000_000, out_amount=150_000_000,
        in_usd=150, out_usd=150,
    )
    client, calls = client_for([buy, sol])
    provider = JupiterPaperQuoteProvider(client)
    token = {
        "token_address": TOKEN_MINT,
        "verified_mint_address": TOKEN_MINT,
        "verified_token_decimals": 6,
    }
    quote = provider.execution_quote(
        token, {}, {"position": {"notional_usd": 100}},
    )

    assert calls[0][1]["params"]["amount"] == "100000000"
    assert calls[0][1]["params"]["inputMint"] == USDC_MINT
    assert calls[0][1]["params"]["outputMint"] == TOKEN_MINT
    assert quote["price_usd"] == pytest.approx(0.25)
    assert quote["fee_pct"] == pytest.approx(0.1)
    assert quote["network_fee_usd"] == pytest.approx(0.00075)
    assert quote["token_decimals"] == 6


def test_position_quote_uses_sell_side_amount_and_price():
    sell = payload(
        input_mint=TOKEN_MINT, output_mint=USDC_MINT,
        amount=4_000_000, out_amount=1_000_000,
        in_usd=1, out_usd=1, signatureFeeLamports=0,
    )
    client, calls = client_for([sell])
    provider = JupiterPaperQuoteProvider(client)
    result = provider.portfolio_quote({
        "token_address": TOKEN_MINT, "token_decimals": 6, "quantity": 4,
    })
    assert calls[0][1]["params"]["inputMint"] == TOKEN_MINT
    assert calls[0][1]["params"]["outputMint"] == USDC_MINT
    assert calls[0][1]["params"]["amount"] == "4000000"
    assert result["price_usd"] == pytest.approx(0.25)


def test_rent_requirement_blocks_until_accounting_models_rent():
    rent = payload(rentFeeLamports=2039280)
    client, _ = client_for([rent])
    provider = JupiterPaperQuoteProvider(client)
    token = {
        "token_address": TOKEN_MINT, "verified_mint_address": TOKEN_MINT,
        "verified_token_decimals": 6,
    }
    with pytest.raises(JupiterQuoteError, match="rent"):
        provider.market_snapshot(token, {})


def test_stale_quote_timestamp_is_rejected():
    client, _ = client_for([])
    provider = JupiterPaperQuoteProvider(client, max_quote_age_seconds=15)
    quote = {
        "retrieved_at": "2020-01-01T00:00:00+00:00",
        "price_impact_pct": 0.1, "slippage_bps": 100,
        "rent_fee_lamports": 0,
    }
    with pytest.raises(JupiterQuoteError, match="stale"):
        provider._check_quote_limits(quote)
