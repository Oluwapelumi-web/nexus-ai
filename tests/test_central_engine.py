from datetime import datetime, timezone

from agents.central_engine import CentralEngine


NOW = datetime.now(timezone.utc)


class FakeDiscovery:
    def discover(self):
        return [
            {"token_address": "TokenA", "token_symbol": "AAA"},
            {"token_address": "TokenB", "token_symbol": "BBB"},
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

    def inspect(self, token_address):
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
                {"token_address": "TokenA"},
                {"token_address": "TokenA"},
            ]

    engine, executor = make_engine()
    engine.discovery = DuplicateDiscovery()

    report = engine.run_cycle(now=NOW)

    assert report["discovered_count"] == 2
    assert report["analysed_count"] == 1
    assert len(report["results"]) == 1
