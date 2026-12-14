from datetime import datetime, timezone

import pytest

from agents.central_engine import CentralEngine
from agents.market_analyst import MarketAnalystAgent
from agents.strategy_lab import StrategyLab
from agents.token_discovery import TokenDiscoveryAgent


NOW = datetime.now(timezone.utc)


def market_record(token_address, token_symbol):
    return {
        "chain": "solana",
        "token_address": token_address,
        "token_symbol": token_symbol,
        "price_usd": 0.25,
        "liquidity_usd": 50000.0,
        "volume_24h_usd": 30000.0,
        "price_change_1h_pct": 8.0,
        "price_change_6h_pct": 15.0,
        "price_change_24h_pct": 40.0,
        "buys_1h": 120,
        "sells_1h": 60,
        "received_at": NOW.isoformat(),
        "source": "test fixture",
    }


def dexscreener_pair(
    pair_address,
    quote_address,
    quote_symbol,
    *,
    price,
    liquidity,
    volume,
    buys=120,
    sells=60,
):
    return {
        "chainId": "solana",
        "dexId": "raydium",
        "pairAddress": pair_address,
        "baseToken": {
            "address": "MintA",
            "name": "Example Token",
            "symbol": "AAA",
        },
        "quoteToken": {
            "address": quote_address,
            "symbol": quote_symbol,
        },
        "priceUsd": str(price),
        "liquidity": {"usd": liquidity},
        "volume": {"h24": volume},
        "priceChange": {"h1": 9, "h6": 16, "h24": 40},
        "txns": {
            "h1": {"buys": buys, "sells": sells},
            "h24": {"buys": buys * 4, "sells": sells * 4},
        },
        "url": f"https://dexscreener.com/solana/{pair_address}",
    }


class FakeDiscovery:
    def discover(self):
        return [
            market_record("TokenA", "AAA"),
            market_record("TokenB", "BBB"),
        ]


class FakeAnalyst:
    def analyze(self, token):
        return {"analysis_status": "complete"}


class FakeStrategy:
    def evaluate_token(self, token):
        return {
            "signal": "BUY_CANDIDATE",
            "score": 80,
            "strategy_id": "test-strategy",
            "reference_price_usd": 1.0,
        }


class FakeSafety:
    def __init__(self, safe=True):
        self.safe = safe

    def inspect(self, token_address, pool_inventory=None):
        value = self.safe
        return {
            "token_address": token_address,
            "checked_at": NOW.isoformat(),
            "mint_authority_revoked": value,
            "freeze_authority_revoked": value,
            "lp_locked_or_burned": value,
            "honeypot_check_passed": value,
        }


class FakeRisk:
    def evaluate(self, **kwargs):
        return {
            "decision": "APPROVE",
            "approved": True,
            "execution_authorized": False,
            "position": {"notional_usd": 10},
        }


class FakeExecutor:
    def __init__(self):
        self.entries = []

    def execute_entry(self, **kwargs):
        self.entries.append(kwargs)
        return {"status": "FILLED", "mode": "paper"}

    def get_portfolio(self):
        return {"mode": "paper"}

    def get_trade_history(self):
        return []


class FakeAuditor:
    def audit(self, executor, now=None):
        return {"status": "COMPLETE", "mode": "paper"}


def make_engine(safe=True):
    executor = FakeExecutor()
    engine = CentralEngine(
        discovery=FakeDiscovery(),
        analyst=FakeAnalyst(),
        strategy=FakeStrategy(),
        safety_inspector=FakeSafety(safe=safe),
        risk_command=FakeRisk(),
        executor=executor,
        auditor=FakeAuditor(),
    )
    return engine, executor


def test_cycle_does_not_execute_by_default():
    engine, executor = make_engine()

    report = engine.run_cycle(
        portfolio={"equity_usd": 1000},
        market_snapshot_provider=lambda token, signal: {},
        execution_quote_provider=lambda token, signal, approval: {},
        now=NOW,
    )

    assert report["status"] == "COMPLETED"
    assert engine.last_report is report
    assert report["candidate_count"] == 2
    assert report["executed_count"] == 0
    assert len(executor.entries) == 0
    assert all(
        item["status"] == "APPROVED_NOT_EXECUTED"
        for item in report["results"]
    )


def test_unknown_or_failed_safety_blocks_candidate():
    engine, executor = make_engine(safe=False)

    report = engine.run_cycle(
        portfolio={"equity_usd": 1000},
        market_snapshot_provider=lambda token, signal: {},
        execution_quote_provider=lambda token, signal, approval: {},
        execute_paper=True,
        now=NOW,
    )

    assert report["blocked_count"] == 2
    assert report["executed_count"] == 0
    assert len(executor.entries) == 0
    assert all(item["status"] == "BLOCKED" for item in report["results"])


def test_cpmm_pool_resolution_cannot_bypass_central_lp_literal_true_gate():
    class ResolvedPoolButUnknownTokenWideSafety:
        def inspect(self, token_address, pool_inventory=None):
            return {
                "mint_authority_revoked": True,
                "freeze_authority_revoked": True,
                "lp_locked_or_burned": None,
                "honeypot_check_passed": True,
                "evidence": {"raydium_cpmm_pools": [{"status": "RESOLVED"}]},
            }

    executor = FakeExecutor()
    engine = CentralEngine(
        discovery=FakeDiscovery(), analyst=FakeAnalyst(),
        strategy=FakeStrategy(), safety_inspector=ResolvedPoolButUnknownTokenWideSafety(),
        risk_command=FakeRisk(), executor=executor, auditor=FakeAuditor(),
    )
    report = engine.run_cycle(
        portfolio={"equity_usd": 1000},
        market_snapshot_provider=lambda token, signal: {},
        execution_quote_provider=lambda token, signal, approval: {},
        execute_paper=True, now=NOW,
    )

    assert report["blocked_count"] == 2
    assert report["executed_count"] == 0
    assert executor.entries == []


def test_missing_portfolio_blocks_risk_evaluation():
    engine, executor = make_engine()

    report = engine.run_cycle(
        market_snapshot_provider=lambda token, signal: {},
        execution_quote_provider=lambda token, signal, approval: {},
        execute_paper=True,
        now=NOW,
    )

    assert report["executed_count"] == 0
    assert len(executor.entries) == 0
    assert all(item["blocked_at"] == "risk" for item in report["results"])


def test_missing_market_snapshot_provider_blocks_candidate():
    engine, executor = make_engine()

    report = engine.run_cycle(
        portfolio={"equity_usd": 1000},
        execute_paper=True,
        now=NOW,
    )

    assert report["executed_count"] == 0
    assert len(executor.entries) == 0
    assert all(item["blocked_at"] == "risk" for item in report["results"])


def test_missing_execution_quote_blocks_after_risk_approval():
    engine, executor = make_engine()

    report = engine.run_cycle(
        portfolio={"equity_usd": 1000},
        market_snapshot_provider=lambda token, signal: {},
        execute_paper=True,
        now=NOW,
    )

    assert report["executed_count"] == 0
    assert len(executor.entries) == 0
    assert all(item["blocked_at"] == "execution" for item in report["results"])


def test_valid_dependencies_allow_explicit_paper_execution():
    engine, executor = make_engine()

    report = engine.run_cycle(
        portfolio={"equity_usd": 1000},
        market_snapshot_provider=lambda token, signal: {
            "chain": "solana",
            "token_address": token["token_address"],
        },
        execution_quote_provider=lambda token, signal, approval: {
            "chain": "solana",
            "token_address": token["token_address"],
            "price_usd": 1.0,
        },
        execute_paper=True,
        now=NOW,
    )

    assert report["executed_count"] == 2
    assert len(executor.entries) == 2
    assert all(
        item["status"] == "PAPER_EXECUTED"
        for item in report["results"]
    )
    assert report["live_execution_enabled"] is False


def test_duplicate_discovery_addresses_are_processed_once():
    class DuplicateDiscovery:
        def discover(self):
            return [
                market_record("TokenA", "AAA"),
                market_record("TokenA", "AAA"),
            ]

    engine, executor = make_engine()
    engine.discovery = DuplicateDiscovery()

    report = engine.run_cycle(now=NOW)

    assert report["discovered_count"] == 2
    assert report["analysed_count"] == 1
    assert len(report["results"]) == 1


def test_duplicate_grouping_preserves_all_pool_evidence_and_passes_inventory():
    class DuplicateDiscovery:
        def discover(self):
            return [
                {
                    "token_address": "TokenA",
                    "pool_inventory": {
                        "pools": [{
                            **market_record("TokenA", "AAA"),
                            "pair_address": "Pool1",
                        }]
                    },
                },
                {
                    "token_address": "TokenA",
                    "pool_inventory": {
                        "pools": [{
                            **market_record("TokenA", "AAA"),
                            "pair_address": "Pool2",
                        }]
                    },
                },
            ]

    class CapturingSafety(FakeSafety):
        def __init__(self):
            super().__init__()
            self.inventories = []

        def inspect(self, token_address, pool_inventory=None):
            self.inventories.append(pool_inventory)
            return super().inspect(token_address, pool_inventory=pool_inventory)

    executor = FakeExecutor()
    safety = CapturingSafety()
    engine = CentralEngine(
        discovery=DuplicateDiscovery(), analyst=FakeAnalyst(),
        strategy=FakeStrategy(), safety_inspector=safety,
        risk_command=FakeRisk(), executor=executor, auditor=FakeAuditor(),
    )
    report = engine.run_cycle(now=NOW)

    assert report["analysed_count"] == 1
    assert len(safety.inventories) == 1
    assert [pool["pair_address"] for pool in safety.inventories[0]["pools"]] == [
        "Pool1", "Pool2"
    ]


def test_dexscreener_inventory_selects_primary_pool_and_carries_strategy_fields(
    monkeypatch,
):
    dex_pairs = [
        dexscreener_pair(
            "POOL-B", "QuoteB", "USDT", price=0.25,
            liquidity=20000, volume=6000,
        ),
        dexscreener_pair(
            "POOL-Z", "QuoteZ", "SOL", price=0.75,
            liquidity=80000, volume=70000,
        ),
        dexscreener_pair(
            "POOL-A", "QuoteA", "USDC", price=0.5,
            liquidity=80000, volume=40000, buys=90, sells=30,
        ),
    ]
    discovery = TokenDiscoveryAgent()

    def provider_response(endpoint):
        if endpoint == "/token-profiles/latest/v1":
            return [{"chainId": "solana", "tokenAddress": "MintA"}]
        if endpoint == "/token-pairs/v1/solana/MintA":
            return dex_pairs
        raise AssertionError(f"Unexpected discovery endpoint: {endpoint}")

    monkeypatch.setattr(discovery, "_get", provider_response)

    class CapturingSafety(FakeSafety):
        def __init__(self):
            super().__init__()
            self.inventory = None

        def inspect(self, token_address, pool_inventory=None):
            self.inventory = pool_inventory
            return super().inspect(token_address, pool_inventory=pool_inventory)

    safety = CapturingSafety()
    engine = CentralEngine(
        discovery=discovery,
        analyst=MarketAnalystAgent(),
        strategy=StrategyLab(),
        safety_inspector=safety,
        risk_command=FakeRisk(),
        executor=FakeExecutor(),
        auditor=FakeAuditor(),
    )
    market_inputs = []

    report = engine.run_cycle(
        portfolio={"equity_usd": 1000.0},
        market_snapshot_provider=lambda token, signal: (
            market_inputs.append(token) or {}
        ),
        now=NOW,
    )

    assert report["analysed_count"] == 1
    assert report["candidate_count"] == 1
    assert report["results"][0]["stages"]["strategy"]["signal"] == (
        "BUY_CANDIDATE"
    )
    assert market_inputs[0]["pair_address"] == "POOL-A"
    assert market_inputs[0]["price_usd"] == 0.5
    assert market_inputs[0]["liquidity_usd"] == 80000.0
    assert market_inputs[0]["volume_24h_usd"] == 40000.0
    assert market_inputs[0]["price_change_1h_pct"] == 9.0
    assert market_inputs[0]["price_change_6h_pct"] == 16.0
    assert market_inputs[0]["buys_1h"] == 90
    assert market_inputs[0]["sells_1h"] == 30
    assert safety.inventory is not None
    assert [pool["pair_address"] for pool in safety.inventory["pools"]] == [
        "POOL-B", "POOL-Z", "POOL-A"
    ]
    assert safety.inventory["pools"][2]["source_payload"] == dex_pairs[2]


@pytest.mark.parametrize(
    "inventory",
    [
        {"pools": "malformed"},
        {"pools": [None]},
        {"pools": [{**market_record("MintA", "AAA"), "pair_address": "P", "volume_24h_usd": None}]},
        {"pools": [{**market_record("MintA", "AAA"), "pair_address": "P", "price_usd": None, "base_price_usd": 10.0, "token_side": "quote"}]},
        {"pools": [{**market_record("MintA", "AAA"), "pair_address": "P", "received_at": "2020-01-01T00:00:00+00:00"}]},
        {"pools": [{**market_record("MintA", "AAA"), "pair_address": "P", "received_at": "2026-12-10T12:00:00"}]},
    ],
)
def test_missing_or_malformed_pool_market_data_blocks_explicitly(inventory):
    class Discovery:
        def discover(self):
            return [{"token_address": "MintA", "pool_inventory": inventory}]

    engine, _ = make_engine()
    engine.discovery = Discovery()

    report = engine.run_cycle(now=NOW)

    assert report["results"][0]["status"] == "BLOCKED"
    assert report["results"][0]["blocked_at"] == "market_analysis"
    assert "pool" in report["results"][0]["reason"].lower()
    assert report["analysed_count"] == 0
