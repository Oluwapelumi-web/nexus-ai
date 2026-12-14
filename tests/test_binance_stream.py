import asyncio

import pytest

from market_data.binance_stream import BinanceStreamClient


async def receive_event(event):
    pass


@pytest.fixture
def stream():
    return BinanceStreamClient(
        on_message=receive_event,
        symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT"),
        intervals=("15m",),
    )


def test_builds_combined_stream_url(stream):
    url = stream._build_url()

    assert url.startswith(
        "wss://stream.binance.com:9443/stream?streams="
    )
    assert "btcusdt@ticker" in url
    assert "ethusdt@ticker" in url
    assert "solusdt@ticker" in url
    assert "btcusdt@kline_15m" in url


def test_normalizes_ticker_message(stream):
    payload = {
        "stream": "btcusdt@ticker",
        "data": {
            "e": "24hrTicker",
            "E": 1700000000000,
            "s": "BTCUSDT",
            "p": "500.00",
            "P": "0.52",
            "c": "96500.12",
        },
    }

    event = stream._normalize_message(payload)

    assert event == {
        "type": "ticker",
        "symbol": "BTCUSDT",
        "price": "96500.12",
        "price_change": "500.00",
        "price_change_percent": "0.52",
        "event_time": 1700000000000,
    }


def test_normalizes_kline_message(stream):
    payload = {
        "stream": "btcusdt@kline_15m",
        "data": {
            "e": "kline",
            "E": 1700000000000,
            "k": {
                "t": 1700000000000,
                "s": "BTCUSDT",
                "i": "15m",
                "o": "96000.00",
                "h": "97000.00",
                "l": "95000.00",
                "c": "96500.00",
                "v": "125.5",
                "x": False,
            },
        },
    }

    event = stream._normalize_message(payload)

    assert event["type"] == "kline"
    assert event["symbol"] == "BTCUSDT"
    assert event["interval"] == "15m"
    assert event["candle"] == {
        "time": 1700000000,
        "open": 96000.0,
        "high": 97000.0,
        "low": 95000.0,
        "close": 96500.0,
        "volume": 125.5,
        "closed": False,
    }


def test_rejects_non_finite_prices(stream):
    with pytest.raises(ValueError, match="Non-finite"):
        stream._number("nan")


def test_rejects_invalid_kline_price_range(stream):
    payload = {
        "data": {
            "e": "kline",
            "E": 1700000000000,
            "k": {
                "t": 1700000000000,
                "s": "BTCUSDT",
                "i": "15m",
                "o": "100",
                "h": "90",
                "l": "95",
                "c": "98",
                "v": "10",
                "x": False,
            },
        },
    }

    with pytest.raises(ValueError, match="Invalid candle price range"):
        stream._normalize_message(payload)


def test_ignores_unknown_event(stream):
    assert stream._normalize_message({
        "data": {"e": "unknownEvent"}
    }) is None


def test_rejects_invalid_symbols():
    with pytest.raises(ValueError, match="Invalid trading symbol"):
        BinanceStreamClient(
            on_message=receive_event,
            symbols=("BTC/USDT",),
        )


def test_rejects_invalid_intervals():
    with pytest.raises(ValueError, match="Unsupported interval"):
        BinanceStreamClient(
            on_message=receive_event,
            intervals=("2h",),
        )


def test_stop_cancels_stream_task_even_before_connection_is_established(stream):
    started = asyncio.Event()

    async def pending_connection():
        started.set()
        await asyncio.Event().wait()

    async def exercise():
        stream._task = asyncio.create_task(pending_connection())
        await started.wait()
        await stream.stop()

    asyncio.run(exercise())

    assert stream._task is None
    assert stream.is_connected is False
