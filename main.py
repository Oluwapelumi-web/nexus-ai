import asyncio
from contextlib import asynccontextmanager
import threading

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from api.owner import auth_router, owner_router
from api.owner_auth import OwnerDeviceStore
from api.customer import router as customer_router
from api.customer_accounts import CustomerAccountStore, CustomerPortfolioRegistry
from api.read_only import router as read_only_api_router
from agents.central_engine import CentralEngine
from agents.portfolio_manager import PortfolioManager
from agents.trade_executor import PaperTradeExecutor
from config.settings import settings
from market_data.binance_stream import BinanceStreamClient
from market_data.service import MarketDataService
from market_data.jupiter_quotes import JupiterPaperQuoteProvider, JupiterSwapQuoteClient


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
        starting_balance_usd=settings.paper_starting_balance,
    )

    portfolio_manager = PortfolioManager(
        executor=executor,
        database_path="data/nexus_paper_trading.sqlite3",
    )

    central_engine = CentralEngine(
        executor=executor,
        portfolio_manager=portfolio_manager,
    )
    customer_quote_provider = JupiterPaperQuoteProvider(
        JupiterSwapQuoteClient(api_key=settings.jupiter_api_key),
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
    app.state.customer_accounts = CustomerAccountStore()
    app.state.customer_portfolios = CustomerPortfolioRegistry()
    app.state.owner_device_store = OwnerDeviceStore()
    app.state.customer_market_snapshot_provider = customer_quote_provider.market_snapshot
    app.state.customer_execution_quote_provider = customer_quote_provider.execution_quote
    app.state.customer_portfolio_quote_provider = customer_quote_provider.portfolio_quote
    app.state.market_data_service = MarketDataService()
    app.state.intelligence_cycle_request_lock = asyncio.Lock()
    app.state.paper_cycle_progress_lock = threading.Lock()

    await stream.start()

    try:
        yield
    finally:
        for task_prefix in ("intelligence_cycle", "paper_cycle"):
            cycle_done = getattr(app.state, f"{task_prefix}_done", None)
            cycle_thread = getattr(app.state, f"{task_prefix}_thread", None)
            if cycle_done is not None and cycle_thread is not None and not cycle_done.is_set():
                await cycle_done.wait()
        await stream.stop()
        await app.state.market_data_service.close()


app = FastAPI(
    lifespan=lifespan,
    title=settings.project_name,
    version=settings.version,
    description="NEXUS Autonomous Crypto Trading Intelligence",
)

app.include_router(read_only_api_router)
app.include_router(auth_router)
app.include_router(owner_router)
app.include_router(customer_router)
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
        "trading_mode": settings.trading_mode,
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
