import json
import tempfile
import asyncio
from types import SimpleNamespace

import pytest

from fastapi import HTTPException
from starlette.requests import Request

from agents.portfolio_manager import PortfolioManager
from agents.trade_executor import PaperTradeExecutor
from api.owner_auth import CSRF_COOKIE_NAME, OwnerDeviceStore, SESSION_COOKIE_NAME
from api.read_only import router
from config.settings import settings
from main import MarketStreamHub, app as main_app


class FakeEngine:
    def __init__(self, last_report=None, intelligence_report=None):
        self.last_report = last_report
        self.intelligence_report = intelligence_report
        self.run_cycle_calls = 0

    def run_cycle(self, **kwargs):
        self.run_cycle_calls += 1
        raise AssertionError("Read-only API must not run a trading cycle.")

    def get_intelligence_report(self):
        return self.intelligence_report

    def get_agent_activity(self):
        return {}

    def get_intelligence_progress(self):
        return {"status": "NOT_YET_RUN", "cycle_id": None}


class FakeStream:
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    intervals = ("1m",)

    def __init__(self, connected=False):
        self.is_connected = connected


def make_client(**state):
    unauthenticated = state.pop("unauthenticated", False)
    auth_tempdir = tempfile.TemporaryDirectory()
    sessions = OwnerDeviceStore(f"{auth_tempdir.name}/owner-auth.sqlite3")
    credential = None
    csrf = None
    if not unauthenticated:
        code = sessions.issue_enrollment_code()
        credential, csrf, _ = sessions.enroll(code)
    app = SimpleNamespace(state=SimpleNamespace(
        **state, owner_device_store=sessions, _owner_auth_tempdir=auth_tempdir,
    ))
    cookie = None if credential is None else (
        f"{SESSION_COOKIE_NAME}={credential}; {CSRF_COOKIE_NAME}={csrf}"
    )
    return DirectRouterClient(app, cookie=cookie)


def test_main_registers_all_read_only_api_routes():
    paths = set(main_app.openapi()["paths"])
    assert {
        "/api/status", "/api/market", "/api/candles", "/api/portfolio",
        "/api/performance", "/api/discovery", "/api/safety",
        "/api/agents", "/api/intelligence-cycle", "/api/auth/login",
        "/api/auth/enroll", "/api/auth/session", "/api/auth/logout", "/api/owner/paper-cycle",
        "/api/owner/cycle-history",
        "/api/owner/cycle-reports/{cycle_id}",
        "/api/owner/cycle-reports/{cycle_id}/export",
        "/api/owner/portfolio/baseline-adjustment",
        "/api/customer/register", "/api/customer/login", "/api/customer/session",
        "/api/customer/logout", "/api/customer/portfolio",
        "/api/customer/performance",
        "/api/customer/discovery", "/api/customer/intelligence-cycle", "/api/customer/paper-order",
        "/api/customer/portfolio/starting-balance",
        "/api/owner/intelligence-cycle", "/api/owner/agents",
    } <= paths


class APIResult:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.body = body
        self.text = json.dumps(body)

    def json(self):
        return self.body


class DirectRouterClient:
    """Invoke registered handlers without network access or app lifespan."""

    def __init__(self, app, cookie=None):
        self.app = app
        self.cookie = cookie

    def get(self, path):
        route = next(route for route in router.routes if route.path == path)
        request = Request({
            "type": "http", "app": self.app, "method": "GET",
            "path": path,
            "headers": [] if self.cookie is None else [(b"cookie", self.cookie.encode())],
        })
        try:
            return APIResult(200, route.endpoint(request))
        except HTTPException as exc:
            return APIResult(exc.status_code, {"detail": exc.detail})


def test_status_reports_actual_configuration_and_capability_states(monkeypatch):
    monkeypatch.setattr(settings, "trading_mode", "paper")
    executor = PaperTradeExecutor(starting_balance_usd=321.0)
    manager = SimpleNamespace(executor=executor)
    engine = FakeEngine()
    client = make_client(
        paper_executor=executor, portfolio_manager=manager,
        central_engine=engine, binance_stream=FakeStream(False),
        market_hub=MarketStreamHub(),
    )

    response = client.get("/api/status")

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["trading_mode"] == "paper"
    assert body["live_execution_enabled"] is False
    assert body["services"]["central_engine"] == "configured"
    assert body["capabilities"]["discovery"] == "not_yet_run"
    assert body["capabilities"]["safety"] == "not_yet_run"
    assert body["binance_stream"] == {"connected": False, "has_received_data": False}
    assert engine.run_cycle_calls == 0


def test_market_returns_only_cached_binance_events_and_timestamps():
    hub = MarketStreamHub()
    hub.latest[("ticker", "BTCUSDT", None)] = {
        "type": "ticker", "symbol": "BTCUSDT", "price": "64000.1",
        "event_time": 1700000000000,
    }
    hub.latest[("kline", "SOLUSDT", "1m")] = {
        "type": "kline", "symbol": "SOLUSDT", "interval": "1m",
        "event_time": 1700000000000,
        "candle": {"time": 1699999980, "close": 145.2, "closed": False},
    }
    client = make_client(market_hub=hub, binance_stream=FakeStream(True))

    response = client.get("/api/market")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "available"
    assert body["data"]["supported_symbols"] == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert body["data"]["stream_intervals"] == ["1m"]
    assert body["data"]["tickers"][0]["price"] == "64000.1"
    assert body["data"]["latest_candles"][0]["interval"] == "1m"
    assert body["data"]["tickers"][0]["timestamp"].startswith("2023-11-14T")


def test_market_unavailable_when_stream_has_no_cached_events():
    client = make_client(market_hub=MarketStreamHub(), binance_stream=FakeStream(False))
    response = client.get("/api/market")
    assert response.status_code == 503
    assert response.json()["detail"]["status"] == "unavailable"


def test_candle_history_uses_validated_symbol_interval_and_market_service():
    class CandleService:
        async def get_klines(self, **kwargs):
            assert kwargs == {"symbol": "SOLUSDT", "interval": "15m", "limit": 25}
            return [{"time": 1, "open": 2.0, "high": 3.0, "low": 1.0, "close": 2.5, "volume": 4.0}]

    client = make_client(market_data_service=CandleService())
    route = next(route for route in router.routes if route.path == "/api/candles")
    request = Request({
        "type": "http", "app": client.app, "method": "GET", "path": "/api/candles", "headers": [],
    })
    result = asyncio.run(route.endpoint(request, "SOLUSDT", "15m", 25))
    assert result["status"] == "available"
    assert result["data"][0]["close"] == 2.5

    with pytest.raises(HTTPException) as exc:
        asyncio.run(route.endpoint(request, "DOGEUSDT", "15m", 25))
    assert exc.value.status_code == 422


def test_portfolio_reads_actual_sqlite_backed_empty_paper_ledger(tmp_path):
    executor = PaperTradeExecutor(starting_balance_usd=725.5)
    manager = PortfolioManager(
        executor=executor, database_path=str(tmp_path / "paper.sqlite3")
    )
    # The manager's richer valuation method can persist a daily baseline.
    # This API deliberately reads the executor snapshot without calling it.
    manager.get_portfolio = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("API must not trigger valuation or persistence writes.")
    )
    client = make_client(portfolio_manager=manager)

    response = client.get("/api/portfolio")

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["mode"] == "paper"
    assert body["live_execution_enabled"] is False
    assert body["configured_starting_balance_usd"] == settings.paper_starting_balance
    assert body["paper_balance_usd"] == 725.5
    assert body["equity_usd"] == 725.5
    assert body["open_positions"] == []
    assert body["trade_history"] == []
    assert manager.daily_baselines == {}


def test_portfolio_provider_failure_is_explicit():
    class BrokenExecutor:
        def get_portfolio(self):
            raise RuntimeError("provider detail should not leak")

        def get_trade_history(self):
            return []

    client = make_client(portfolio_manager=SimpleNamespace(executor=BrokenExecutor()))
    response = client.get("/api/portfolio")
    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == "Paper portfolio data could not be read."


def test_performance_not_yet_run_and_actual_latest_audit_is_exposed():
    client = make_client(central_engine=FakeEngine())
    missing = client.get("/api/performance")
    assert missing.status_code == 200
    assert missing.json()["status"] == "not_yet_run"

    report = {
        "cycle_id": "cycle-1", "finished_at": "2026-12-10T00:00:00+00:00",
        "audit": {"status": "PASS", "realized_pnl_usd": 0.0},
        "results": [],
    }
    client = make_client(central_engine=FakeEngine(report))
    result = client.get("/api/performance").json()
    assert result["status"] == "available"
    assert result["data"]["realized_pnl_usd"] == 0.0
    assert result["cycle_id"] == "cycle-1"


def test_discovery_missing_and_nonretained_results_are_explicit_without_fetching():
    engine = FakeEngine()
    client = make_client(central_engine=engine)
    first = client.get("/api/discovery").json()
    assert first["status"] == "not_yet_run"
    assert first["data"] is None
    assert engine.run_cycle_calls == 0

    engine.intelligence_report = {"discovered_count": 3, "results": []}
    second = client.get("/api/discovery").json()
    assert second["status"] == "available"
    assert second["discovered_count"] == 3
    assert second["data"] == []


def test_safety_preserves_unknown_blocked_and_coverage_evidence():
    report = {
        "cycle_id": "cycle-2", "finished_at": "2026-12-10T00:00:00+00:00",
        "results": [
            {
                "token_address": "MintUnknown", "status": "BLOCKED",
                "blocked_at": "token_safety", "reason": "LP evidence unknown",
                "stages": {"token_safety": {
                    "token_address": "MintUnknown", "status": "UNKNOWN",
                    "lp_locked_or_burned": None, "checks": {
                        "lp_locked_or_burned": {
                            "status": "UNKNOWN", "value": None,
                            "reason": "Fetch failed: https://rpc.example/?token=hidden",
                        },
                    },
                    "evidence": {"pool_inventory": {
                        "source": "DexScreener", "coverage_complete": False,
                        "coverage": "dexscreener_indexed_pools_only",
                        "pools": [{"pair_address": "PoolA", "dex": "raydium",
                                   "source_payload": {"private": "omit"}}],
                    }},
                }},
            },
            {
                "token_address": "MintBlocked", "status": "BLOCKED",
                "blocked_at": "token_safety", "reason": "Safety inspection failed",
                "stages": {},
            },
        ],
    }
    client = make_client(central_engine=FakeEngine(intelligence_report=report))

    response = client.get("/api/safety")

    assert response.status_code == 200
    body = response.json()
    assert body["data"][0]["status"] == "UNKNOWN"
    assert body["data"][0]["cycle_status"] == "BLOCKED"
    assert body["data"][0]["inspection"]["lp_locked_or_burned"] is None
    inventory = body["data"][0]["inspection"]["evidence"]["pool_inventory"]
    assert inventory["coverage_complete"] is False
    assert "source_payload" not in inventory["pools"][0]
    assert "hidden" not in response.text
    assert "provider URL redacted" in response.text
    assert body["data"][1]["status"] == "BLOCKED"


def test_read_only_endpoints_never_run_cycles_or_execution_and_do_not_leak_secrets(monkeypatch):
    monkeypatch.setattr(settings, "solana_rpc_url", "https://rpc.example/?token=do-not-return")
    engine = FakeEngine()
    executor = PaperTradeExecutor()
    client = make_client(
        central_engine=engine,
        paper_executor=executor,
        portfolio_manager=SimpleNamespace(executor=executor),
        market_hub=MarketStreamHub(), binance_stream=FakeStream(False),
    )

    responses = [
        client.get("/api/status"), client.get("/api/market"),
        client.get("/api/portfolio"), client.get("/api/performance"),
        client.get("/api/discovery"), client.get("/api/safety"),
    ]
    joined = " ".join(response.text for response in responses)
    assert "do-not-return" not in joined
    assert engine.run_cycle_calls == 0
    assert executor.orders == {}
    assert executor.trades == []


def test_public_requests_cannot_read_private_portfolio_or_performance():
    executor = PaperTradeExecutor(starting_balance_usd=999.0)
    manager = SimpleNamespace(executor=executor)
    client = make_client(
        unauthenticated=True,
        portfolio_manager=manager,
        central_engine=FakeEngine(),
    )
    assert client.get("/api/status").status_code == 200
    for path in ("/api/portfolio", "/api/performance"):
        response = client.get(path)
        assert response.status_code == 401
        assert "999.0" not in response.text


def test_status_and_portfolio_report_reconciled_empty_account_balance(tmp_path):
    db_path = tmp_path / "persisted.sqlite3"
    PortfolioManager(PaperTradeExecutor(starting_balance_usd=1000.0), str(db_path))
    executor = PaperTradeExecutor(starting_balance_usd=settings.paper_starting_balance)
    manager = PortfolioManager(executor=executor, database_path=str(db_path))
    engine = FakeEngine(
        last_report={"cycle_id": "p-1", "audit": {"status": "COMPLETE"}},
        intelligence_report={"cycle_id": "i-1", "status": "COMPLETED", "results": []},
    )
    client = make_client(
        paper_executor=executor,
        portfolio_manager=manager,
        central_engine=engine,
        binance_stream=FakeStream(True),
        market_hub=MarketStreamHub(),
    )

    status_data = client.get("/api/status").json()["data"]
    assert status_data["capabilities"]["discovery"] == "available"
    assert status_data["capabilities"]["performance"] == "available"

    portfolio_data = client.get("/api/portfolio").json()["data"]
    assert portfolio_data["configured_starting_balance_usd"] == settings.paper_starting_balance
    assert portfolio_data["starting_balance_usd"] == settings.paper_starting_balance
    assert portfolio_data["paper_balance_usd"] == settings.paper_starting_balance
    assert portfolio_data["equity_usd"] == settings.paper_starting_balance
    assert portfolio_data["baseline_adjustment_count"] == 1
    assert portfolio_data["net_baseline_adjustment_usd"] == settings.paper_starting_balance - 1000.0
