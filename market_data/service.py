import time

from market_data.binance_client import BinanceClient

class MarketDataError(Exception):
    pass

class MarketDataService:
    def __init__(self, client=None, cache_ttl=5.0):
        if cache_ttl < 0:
            raise ValueError("cache_ttl cannot be negative")

        self.client = client or BinanceClient()
        self.cache_ttl = float(cache_ttl)
        self._cache = {}

    async def get_klines(
        self,
        symbol="BTCUSDT",
        interval="15m",
        limit=100,
    ):
        symbol = symbol.upper()
        cache_key = (symbol, interval, limit)
        now = time.monotonic()

        cached = self._cache.get(cache_key)

        if cached is not None:
            expires_at, candles = cached

            if now < expires_at:
                return [candle.copy() for candle in candles]

            self._cache.pop(cache_key, None)

        try:
            candles = await self.client.get_klines(
                symbol=symbol,
                interval=interval,
                limit=limit,
            )
        except Exception as exc:
            raise MarketDataError(
                f"Market data request failed: {exc}"
            ) from exc

        if not isinstance(candles, list):
            raise MarketDataError("Invalid candle response")

        required = {
            "time", "open", "high", "low", "close", "volume"
        }

        for candle in candles:
            if not isinstance(candle, dict):
                raise MarketDataError("Invalid candle format")

            if not required.issubset(candle):
                raise MarketDataError(
                    "Candle is missing required fields"
                )

        if self.cache_ttl > 0:
            self._cache[cache_key] = (
                time.monotonic() + self.cache_ttl,
                [candle.copy() for candle in candles],
            )

        return [candle.copy() for candle in candles]

    async def get_ticker_price(self, symbol="BTCUSDT"):
        symbol = symbol.upper()
        cache_key = ("ticker", symbol)
        now = time.monotonic()

        cached = self._cache.get(cache_key)

        if cached is not None:
            expires_at, ticker = cached
            if now < expires_at:
                return ticker.copy()
            self._cache.pop(cache_key, None)

        try:
            ticker = await self.client.get_ticker_price(symbol)
        except Exception as exc:
            raise MarketDataError(
                f"Market ticker request failed: {exc}"
            ) from exc

        if (
            not isinstance(ticker, dict)
            or ticker.get("symbol") != symbol
            or not isinstance(ticker.get("price"), str)
        ):
            raise MarketDataError("Invalid ticker response")

        if self.cache_ttl > 0:
            self._cache[cache_key] = (
                time.monotonic() + self.cache_ttl,
                ticker.copy(),
            )

        return ticker.copy()

    async def close(self):
        await self.client.close()
