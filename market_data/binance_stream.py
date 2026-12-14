import asyncio
import inspect
import json
import logging
import math
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from websockets.asyncio.client import connect

from config.settings import settings


logger = logging.getLogger(__name__)

MarketEventHandler = Callable[[dict], Awaitable[None]]


class BinanceStreamError(Exception):
    """Raised when Binance stream configuration or data is invalid."""


class BinanceStreamClient:
    ALLOWED_INTERVALS = {"1m", "5m", "15m", "1h", "4h", "1d"}

    def __init__(
        self,
        on_message: MarketEventHandler,
        symbols=("BTCUSDT",),
        intervals=("15m",),
    ):
        if not callable(on_message):
            raise ValueError("on_message must be callable")

        self.on_message = on_message
        self.symbols = tuple(
            symbol.upper() for symbol in symbols
        )
        self.intervals = tuple(intervals)

        if not self.symbols:
            raise ValueError("At least one symbol is required")

        for symbol in self.symbols:
            if not symbol.isalnum():
                raise ValueError(f"Invalid trading symbol: {symbol}")

        for interval in self.intervals:
            if interval not in self.ALLOWED_INTERVALS:
                raise ValueError(f"Unsupported interval: {interval}")

        self._stop_event = asyncio.Event()
        self._task = None
        self._connection = None
        self._connected = False

    @property
    def is_connected(self):
        return self._connected

    def _build_url(self):
        parsed = urlsplit(settings.binance_ws_url)

        if parsed.scheme != "wss" or not parsed.netloc:
            raise BinanceStreamError("Invalid Binance WebSocket URL")

        streams = []

        for symbol in self.symbols:
            symbol = symbol.lower()
            streams.append(f"{symbol}@ticker")

            for interval in self.intervals:
                streams.append(f"{symbol}@kline_{interval}")

        root = f"{parsed.scheme}://{parsed.netloc}"
        return f"{root}/stream?streams={'/'.join(streams)}"

    @staticmethod
    def _number(value):
        number = float(value)

        if not math.isfinite(number):
            raise ValueError("Non-finite market value")

        return number

    def _normalize_message(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("Invalid Binance message")

        data = payload.get("data")

        if not isinstance(data, dict):
            raise ValueError("Missing Binance event data")

        event_type = data.get("e")

        if event_type == "24hrTicker":
            symbol = data.get("s")
            price = data.get("c")

            if not symbol or price is None:
                raise ValueError("Incomplete ticker event")

            self._number(price)

            return {
                "type": "ticker",
                "symbol": symbol,
                "price": str(price),
                "price_change": str(data.get("p", "0")),
                "price_change_percent": str(data.get("P", "0")),
                "event_time": int(data["E"]),
            }

        if event_type == "kline":
            kline = data.get("k")

            if not isinstance(kline, dict):
                raise ValueError("Invalid kline event")

            candle = {
                "time": int(kline["t"] / 1000),
                "open": self._number(kline["o"]),
                "high": self._number(kline["h"]),
                "low": self._number(kline["l"]),
                "close": self._number(kline["c"]),
                "volume": self._number(kline["v"]),
                "closed": bool(kline["x"]),
            }

            if candle["high"] < candle["low"]:
                raise ValueError("Invalid candle price range")

            return {
                "type": "kline",
                "symbol": kline["s"],
                "interval": kline["i"],
                "candle": candle,
                "event_time": int(data["E"]),
            }

        return None

    async def start(self):
        if self._task and not self._task.done():
            raise RuntimeError("Binance stream is already running")

        self._stop_event.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        self._stop_event.set()
        if self._task is not None:
            # A task can still be inside WebSocket DNS/TCP/TLS setup, before
            # ``_connection`` is assigned. Also, waiting for a WebSocket close
            # handshake before cancelling can stall shutdown on a dead peer.
            # Cancellation unwinds the connection context and closes it.
            task = self._task
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        self._connected = False
        self._task = None

    async def _run(self):
        url = self._build_url()
        reconnect_delay = 1
        maximum_delay = 30

        while not self._stop_event.is_set():
            try:
                async with connect(
                    url,
                    open_timeout=10,
                    ping_interval=20,
                    ping_timeout=60,
                    close_timeout=10,
                    max_queue=32,
                ) as websocket:
                    self._connection = websocket
                    self._connected = True
                    reconnect_delay = 1

                    logger.info("Connected to Binance market stream")

                    async for raw_message in websocket:
                        if self._stop_event.is_set():
                            break

                        try:
                            payload = json.loads(raw_message)
                            event = self._normalize_message(payload)

                            if event is not None:
                                result = self.on_message(event)

                                if inspect.isawaitable(result):
                                    await result

                        except (ValueError, TypeError, KeyError) as exc:
                            logger.warning(
                                "Rejected malformed Binance message: %s",
                                exc,
                            )

                        except Exception:
                            logger.exception(
                                "Market event handler failed"
                            )

            except asyncio.CancelledError:
                raise

            except Exception:
                if not self._stop_event.is_set():
                    logger.exception(
                        "Binance stream disconnected; reconnecting"
                    )

            finally:
                self._connection = None
                self._connected = False

            if self._stop_event.is_set():
                break

            logger.info(
                "Retrying Binance connection in %s seconds",
                reconnect_delay,
            )

            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=reconnect_delay,
                )
            except asyncio.TimeoutError:
                pass

            reconnect_delay = min(
                reconnect_delay * 2,
                maximum_delay,
            )
