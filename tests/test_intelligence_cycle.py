import threading
from datetime import datetime, timezone

from agents.central_engine import CentralEngine
from agents.market_analyst import MarketAnalystAgent
from agents.trade_executor import PaperTradeExecutor
from agents.portfolio_manager import PortfolioManager


TOKEN = "So11111111111111111111111111111111111111112"


def pool(pair, *, liquidity, price=2.5, volume=1000):
    return {
        "chain": "solana", "dex": "raydium", "pair_address": pair,
        "token_address": TOKEN, "token_symbol": "NEX", "token_side": "base",
        "quote_address": "USDtMint", "price_usd": price,
        "liquidity_usd": liquidity, "volume_24h_usd": volume,
        "source": "DexScreener", "received_at": "2026-12-10T12:00:00+00:00",
        "source_observed_at": None, "source_timestamp_available": False,
        "source_payload": {"pairAddress": pair},
    }


def discovery_record(*pools):
    return {
        "token_address": TOKEN,
        "pool_inventory": {
            "source": "DexScreener",
            "coverage": "dexscreener_indexed_pools_only",
            "coverage_complete": False,
            "token_address": TOKEN,
            "pools": list(pools),
        },
    }


class FakeDiscovery:
    def __init__(self, records=None, error=None, started=None, release=None):
        self.records = records or []
        self.error = error
        self.started = started
        self.release = release
        self.calls = 0

    def discover(self):
        self.calls += 1
        if self.started:
            self.started.set()
        if self.release:
            self.release.wait(timeout=2)
        if self.error:
            raise self.error
        return self.records


class FakeSafety:
    def __init__(self):
        self.calls = []

    def inspect(self, mint, pool_inventory=None):
        self.calls.append((mint, pool_inventory))
        return {
            "token_address": mint, "status": "UNKNOWN",
            "lp_locked_or_burned": None, "honeypot_check_passed": None,
            "checks": {"lp_locked_or_burned": {"status": "UNKNOWN", "value": None}},
            "evidence": {"pool_inventory": pool_inventory},
        }


class NeverCall:
    def __init__(self):
        self.calls = 0

    def evaluate_token(self, *_args, **_kwargs):
        self.calls += 1
        raise AssertionError("Strategy is outside the intelligence-only cycle.")

    def evaluate(self, *_args, **_kwargs):
        self.calls += 1
        raise AssertionError("Risk approval is outside the intelligence-only cycle.")


def test_cycle_groups_duplicate_discoveries_and_preserves_pool_specific_market_data():
    cycle_time = datetime.now(timezone.utc)
    first = pool("Pool-A", liquidity=12000, price=2.5, volume=900)
    second = pool("Pool-B", liquidity=45000, price=6.0, volume=2400)
    first["received_at"] = cycle_time.isoformat()
    second["received_at"] = cycle_time.isoformat()
    discovery = FakeDiscovery([
        discovery_record(first),
        discovery_record(second),
    ])
    safety = FakeSafety()
    strategy = NeverCall()
    risk = NeverCall()
    executor = PaperTradeExecutor()
    engine = CentralEngine(
        discovery=discovery, analyst=MarketAnalystAgent(),
        safety_inspector=safety, strategy=strategy, risk_command=risk,
        executor=executor,
    )

    report = engine.run_intelligence_cycle(now=cycle_time)

    assert report["status"] == "COMPLETED"
    assert report["coverage_complete"] is False
    assert report["candidate_count"] == 1
    assert report["results"][0]["discovery_record"]["pool_inventory"]["pools"] == [first, second]
    market = report["results"][0]["stages"]["market_analysis"]
    assert market["primary_pool"]["pair_address"] == "Pool-B"
    assert market["primary_pool"]["price_usd"] == 6.0
    assert market["primary_pool"]["liquidity_usd"] == 45000.0
    assert market["primary_pool"]["volume_24h_usd"] == 2400.0
    assert safety.calls[0][1]["coverage_complete"] is False
    assert report["results"][0]["stages"]["token_safety"]["status"] == "UNKNOWN"
    assert report["trading_executed"] is False
    assert executor.orders == {}
    assert executor.trades == []
    assert strategy.calls == risk.calls == 0


def test_missing_market_metrics_block_analysis_but_safety_unknown_is_retained():
    record = discovery_record(pool("Pool-Missing", liquidity=12000, volume=None))
    safety = FakeSafety()
    engine = CentralEngine(
        discovery=FakeDiscovery([record]), analyst=MarketAnalystAgent(),
        safety_inspector=safety,
    )

    report = engine.run_intelligence_cycle()
    result = report["results"][0]

    assert result["stages"]["market_analysis"]["status"] == "BLOCKED"
    assert result["stages"]["token_safety"]["status"] == "UNKNOWN"
    assert result["status"] == "BLOCKED"
    assert report["analysed_count"] == 0
    assert report["safety_inspected_count"] == 1


def test_discovery_provider_failure_is_reported_without_provider_secret():
    engine = CentralEngine(
        discovery=FakeDiscovery(error=RuntimeError("https://rpc.example/?token=secret")),
        analyst=MarketAnalystAgent(), safety_inspector=FakeSafety(),
    )

    report = engine.run_intelligence_cycle()

    assert report["status"] == "ERROR"
    assert report["errors"][0]["stage"] == "discovery"
    assert "RuntimeError" in report["errors"][0]["error"]
    assert "secret" not in str(report)
    activity = engine.get_agent_activity()["token_discovery"]
    assert activity["state"] == "ERROR"
    assert activity["cycle_id"] == report["cycle_id"]


def test_failed_intelligence_cycle_is_persisted_and_restored_after_restart(tmp_path):
    executor = PaperTradeExecutor()
    manager = PortfolioManager(
        executor=executor, database_path=str(tmp_path / "cycle-reports.sqlite3"),
    )
    engine = CentralEngine(
        discovery=FakeDiscovery(error=RuntimeError("provider unavailable")),
        analyst=MarketAnalystAgent(), safety_inspector=FakeSafety(),
        executor=executor, portfolio_manager=manager,
    )

    report = engine.run_intelligence_cycle()
    restored = CentralEngine(executor=executor, portfolio_manager=manager)

    assert report["status"] == "ERROR"
    assert manager.get_latest_cycle_report("intelligence_only")["cycle_id"] == report["cycle_id"]
    assert manager.get_cycle_report(report["cycle_id"])["status"] == "ERROR"
    assert restored.get_intelligence_report()["status"] == "ERROR"
    assert restored.get_intelligence_report()["errors"][0]["stage"] == "discovery"


def test_cycle_single_flight_prevents_overlapping_discovery():
    started = threading.Event()
    release = threading.Event()
    discovery = FakeDiscovery([], started=started, release=release)
    engine = CentralEngine(discovery=discovery, safety_inspector=FakeSafety())
    first_result = []
    worker = threading.Thread(target=lambda: first_result.append(engine.run_intelligence_cycle()))
    worker.start()
    assert started.wait(timeout=2)

    second = engine.run_intelligence_cycle()
    assert second["status"] == "BLOCKED"
    assert "already running" in second["reason"]
    assert discovery.calls == 1

    release.set()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert first_result[0]["status"] == "COMPLETED"
    assert discovery.calls == 1


def test_agent_activity_distinguishes_configured_unrun_and_disabled_execution():
    engine = CentralEngine(discovery=FakeDiscovery([]), safety_inspector=FakeSafety())
    before = engine.get_agent_activity()
    assert before["token_discovery"]["state"] == "READY"
    assert before["token_discovery"]["last_execution_at"] is None
    assert before["trade_executor"]["state"] == "BLOCKED"

    report = engine.run_intelligence_cycle()
    after = engine.get_agent_activity()
    assert after["token_discovery"]["state"] == "COMPLETED"
    assert after["token_discovery"]["last_execution_at"] is not None
    assert after["token_discovery"]["cycle_id"] == report["cycle_id"]
    assert after["trade_executor"]["state"] == "BLOCKED"
