import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from market_data.binance_client import BinanceAPIError, BinanceClient


def make_response(payload, status_code=200):
    request = httpx.Request("GET", "https://api.binance.com/api/v3/klines")
    return httpx.Response(status_code, json=payload, request=request)


def run_client_test(test_body):
    async def runner():
        client = BinanceClient()
        try:
            await test_body(client)
        finally:
            await client.close()

    asyncio.run(runner())


def test_get_klines_normalizes_binance_candles():
    async def check(client):
        payload = [[
            1700000000000, "100.0", "110.0", "90.0", "105.0", "12.5"
        ]]
        client.client.get = AsyncMock(return_value=make_response(payload))

        candles = await client.get_klines("BTCUSDT", "15m", 1)

        assert candles == [{
            "time": 1700000000,
            "open": 100.0,
            "high": 110.0,
            "low": 90.0,
            "close": 105.0,
            "volume": 12.5,
        }]
        client.client.get.assert_awaited_once()

    run_client_test(check)


def test_get_klines_rejects_invalid_symbol():
    async def check(client):
        with pytest.raises(ValueError, match="Invalid trading symbol"):
            await client.get_klines("BTC/USDT", "15m", 1)

    run_client_test(check)


def test_get_klines_rejects_unsupported_interval():
    async def check(client):
        with pytest.raises(ValueError, match="Unsupported candle interval"):
            await client.get_klines("BTCUSDT", "2h", 1)

    run_client_test(check)


def test_get_klines_rejects_invalid_limit():
    async def check(client):
        with pytest.raises(ValueError, match="Limit must be between 1 and 1000"):
            await client.get_klines("BTCUSDT", "15m", 1001)

    run_client_test(check)


def test_get_klines_converts_http_errors():
    async def check(client):
        error_response = make_response({"code": -1121, "msg": "Invalid symbol"}, 400)
        client.client.get = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "Bad request", request=error_response.request, response=error_response
            )
        )

        with pytest.raises(BinanceAPIError, match="Binance request failed"):
            await client.get_klines("BTCUSDT", "15m", 1)

    run_client_test(check)


def test_get_klines_rejects_malformed_candles():
    async def check(client):
        client.client.get = AsyncMock(return_value=make_response([["incomplete"]]))

        with pytest.raises(BinanceAPIError, match="Could not normalize Binance candles"):
            await client.get_klines("BTCUSDT", "15m", 1)

    run_client_test(check)
