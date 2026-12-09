import httpx

from config.settings import settings


class BinanceAPIError(Exception):
    pass


class BinanceClient:
    ALLOWED_INTERVALS = {"1m", "5m", "15m", "1h", "4h", "1d"}

    def __init__(self):
        self.client = httpx.AsyncClient(
            base_url=settings.binance_rest_url,
            timeout=10.0,
        )

    async def get_klines(
        self,
        symbol: str = "BTCUSDT",
        interval: str = "15m",
        limit: int = 100,
    ):
        symbol = symbol.upper()

        if not symbol.isalnum():
            raise ValueError("Invalid trading symbol")

        if interval not in self.ALLOWED_INTERVALS:
            raise ValueError("Unsupported candle interval")

        if not 1 <= limit <= 1000:
            raise ValueError("Limit must be between 1 and 1000")

        try:
            response = await self.client.get(
                "/api/v3/klines",
                params={
                    "symbol": symbol,
                    "interval": interval,
                    "limit": limit,
                },
            )
            response.raise_for_status()
            raw_candles = response.json()
        except httpx.HTTPError as exc:
            raise BinanceAPIError(
                f"Binance request failed: {exc}"
            ) from exc

        if not isinstance(raw_candles, list):
            raise BinanceAPIError("Invalid Binance response")

        candles = []

        try:
            for item in raw_candles:
                if not isinstance(item, list) or len(item) < 6:
                    raise ValueError("Invalid candle structure")

                candles.append(
                    {
                        "time": int(item[0] / 1000),
                        "open": float(item[1]),
                        "high": float(item[2]),
                        "low": float(item[3]),
                        "close": float(item[4]),
                        "volume": float(item[5]),
                    }
                )
        except (TypeError, ValueError, IndexError) as exc:
            raise BinanceAPIError(
                "Could not normalize Binance candles"
            ) from exc

        return candles

    async def get_ticker_price(self, symbol="BTCUSDT"):
        symbol = symbol.upper()

        if not symbol.isalnum():
            raise ValueError("Invalid trading symbol")

        try:
            response = await self.client.get(
                "/api/v3/ticker/price",
                params={"symbol": symbol},
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError as exc:
            raise BinanceAPIError(
                f"Binance request failed: {exc}"
            ) from exc

        if not isinstance(payload, dict):
            raise BinanceAPIError("Invalid Binance ticker response")

        price = payload.get("price")

        if payload.get("symbol") != symbol or price is None:
            raise BinanceAPIError("Incomplete Binance ticker response")

        try:
            from decimal import Decimal
            parsed_price = Decimal(str(price))
            if not parsed_price.is_finite() or parsed_price <= 0:
                raise ValueError
        except (ValueError, TypeError, ArithmeticError):
            raise BinanceAPIError("Invalid Binance ticker price")

        return {"symbol": symbol, "price": str(price)}

    async def close(self):
        await self.client.aclose()
