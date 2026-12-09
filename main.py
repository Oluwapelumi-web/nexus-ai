import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from agents.central_engine import CentralEngine
from agents.portfolio_manager import PortfolioManager
from agents.trade_executor import PaperTradeExecutor
from config.settings import settings
from market_data.binance_stream import BinanceStreamClient


class MarketStreamHub:
    def __init__(self):
        self.connections = set()
        self.latest = {}

    async def publish(self, event):
        key = (
            event["type"],
            event["symbol"],
            event.get("interval"),
        )
        self.latest[key] = event

        for queue in tuple(self.connections):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass

            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def connect(self, websocket):
        await websocket.accept()

        queue = asyncio.Queue(maxsize=100)
        self.connections.add(queue)

        for event in self.latest.values():
            queue.put_nowait(event)

        return queue

    def disconnect(self, queue):
        self.connections.discard(queue)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # One executor instance is shared by the manager and central engine.
    executor = PaperTradeExecutor(
        starting_balance_usd=settings.starting_balance,
    )

    portfolio_manager = PortfolioManager(
        executor=executor,
        database_path="data/nexus_paper_trading.sqlite3",
    )

    central_engine = CentralEngine(
        executor=executor,
        portfolio_manager=portfolio_manager,
    )

    hub = MarketStreamHub()

    async def handle_market_event(event):
        await hub.publish(event)

    stream = BinanceStreamClient(
        on_message=handle_market_event,
        symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT"),
        intervals=("1m",),
    )

    app.state.market_hub = hub
    app.state.binance_stream = stream
    app.state.paper_executor = executor
    app.state.portfolio_manager = portfolio_manager
    app.state.central_engine = central_engine

    await stream.start()

    try:
        yield
    finally:
        await stream.stop()


app = FastAPI(
    lifespan=lifespan,
    title=settings.project_name,
    version=settings.version,
    description="NEXUS Autonomous Crypto Trading Intelligence",
)


@app.get("/")
def home():
    return {
        "project": "NEXUS AI",
        "message": "NEXUS is online.",
        "mode": settings.trading_mode,
        "status": "operational",
    }


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "trading_mode": "paper",
        "live_trading_enabled": False,
    }


@app.websocket("/ws/market")
async def market_socket(websocket: WebSocket):
    hub = websocket.app.state.market_hub
    queue = await hub.connect(websocket)

    async def send_events():
        while True:
            event = await queue.get()
            await websocket.send_json(event)

    sender = asyncio.create_task(send_events())

    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        hub.disconnect(queue)
        sender.cancel()

        try:
            await sender
        except asyncio.CancelledError:
            pass
