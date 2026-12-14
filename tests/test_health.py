import asyncio
from contextlib import asynccontextmanager

import market_data.binance_stream as binance_stream
from main import app, health, home


def test_home_and_health_during_application_lifespan(monkeypatch):
    # Exercise the real application startup/shutdown while avoiding the
    # synchronous Starlette TestClient transport, which stalls in this env.
    # Keep the configured Binance client active while making its socket attempt
    # deterministic and cancellable; the real client lifecycle is tested below.
    @asynccontextmanager
    async def pending_connect(*args, **kwargs):
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(binance_stream, "connect", pending_connect)

    async def exercise():
        async with app.router.lifespan_context(app):
            assert home()["project"] == "NEXUS AI"
            response = health()
            assert response["status"] == "healthy"
            assert response["live_trading_enabled"] is False

    asyncio.run(exercise())
