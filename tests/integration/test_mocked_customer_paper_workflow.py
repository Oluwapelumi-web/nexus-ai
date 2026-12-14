"""Deterministic integration coverage; no live providers or transactions."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi import FastAPI, Response
from starlette.requests import Request

from api.customer import (
    CUSTOMER_SESSION_COOKIE,
    get_customer_portfolio,
    get_customer_session,
    register_customer,
    run_customer_paper_cycle,
)
from api.customer_accounts import CustomerAccountStore, CustomerPortfolioRegistry
from agents.central_engine import CentralEngine
from agents.market_analyst import MarketAnalystAgent
from agents.risk_command import RiskCommand
from agents.portfolio_manager import PortfolioManager
from agents.strategy_lab import StrategyLab
from agents.trade_executor import PaperTradeExecutor
from market_data.jupiter_quotes import JupiterPaperQuoteProvider, JupiterSwapQuoteClient, USDC_MINT, WSOL_MINT
from agents.trade_executor import TradeExecutorError


MINT = "So11111111111111111111111111111111111111112"


class MockDiscoveryProvider:
    def discover(self):
        return [{
            "token_address": MINT,
            "pool_inventory": {
                "source": "mocked DexScreener response",
                "coverage": "dexscreener_indexed_pools_only",
                "coverage_complete": False,
                "token_address": MINT,
                "pools": [{
                    "chain": "solana", "token_address": MINT,
                    "token_symbol": "MOCK", "pair_address": "MockPool",
                    "price_usd": 0.25, "liquidity_usd": 50000,
                    "volume_24h_usd": 30000,
                    "price_change_1h_pct": 8, "price_change_6h_pct": 15,
                    "price_change_24h_pct": 20, "buys_1h": 120,
                    "sells_1h": 40, "source": "mocked DexScreener response",
                    "received_at": datetime.now(timezone.utc).isoformat(),
                    "source_observed_at": None,
                }],
            },
        }]


class MockSafetyProvider:
    """Test fixture only; not evidence that production checks currently pass."""

    def __init__(self, checked_at):
        self.checked_at = checked_at

    def inspect(self, mint, pool_inventory=None):
        checks = {
            name: {"value": True, "status": "PASS", "source": "test fixture"}
            for name in (
                "mint_authority_revoked", "freeze_authority_revoked",
                "lp_locked_or_burned", "honeypot_check_passed",
                "token2022_extensions",
            )
        }
        return {
            "token_address": mint, "status": "PASS",
            "execution_safety_verified": True, "checked_at": self.checked_at.isoformat(),
            "checks": checks,
            "mint_authority_revoked": True, "freeze_authority_revoked": True,
            "lp_locked_or_burned": True, "honeypot_check_passed": True,
            "evidence": {
                "pool_inventory": pool_inventory, "test_fixture": True,
                "solana_rpc": {
                    "mint_address": mint, "decimals": 6, "slot": 123,
                },
            },
        }


def test_mocked_provider_workflow_persists_trade_and_isolates_customer_accounts(tmp_path):
    registry = CustomerPortfolioRegistry(str(tmp_path / "customer-portfolios"))
    customer_ids = ["6d09c36b-a67f-4c13-9d71-1a2ddc7c8061", "d262e173-3750-495b-8822-b35f053fcda0"]

    with registry.account(customer_ids[0], 1250) as manager:
        now = datetime.now(timezone.utc)
        engine = CentralEngine(
            discovery=MockDiscoveryProvider(), analyst=MarketAnalystAgent(),
            strategy=StrategyLab(), safety_inspector=MockSafetyProvider(now),
            risk_command=RiskCommand(), executor=manager.executor,
            portfolio_manager=manager,
        )
        report = engine.run_cycle(
            execute_paper=True, cycle_id="mocked-customer-cycle",
            now=now,
            market_snapshot_provider=lambda token, signal: {
                "chain": "solana", "token_address": token["token_address"],
                "observed_at": now.isoformat(), "price_usd": 0.25,
                "liquidity_usd": 50000, "slippage_pct": 0.1,
                "price_impact_pct": 0.1,
            },
            execution_quote_provider=lambda token, signal, approval: {
                "chain": "solana", "token_address": token["token_address"],
                "observed_at": now.isoformat(), "price_usd": 0.25,
                "slippage_pct": 0.1, "fee_pct": 0.1,
                "network_fee_usd": 0.01, "token_decimals": 6,
            },
        )
        assert report["results"][0]["stages"]["risk"]["decision"] == "APPROVE", report["results"][0]["stages"]["risk"]
        assert report["results"][0]["status"] == "PAPER_EXECUTED"
        assert manager.executor.get_portfolio()["starting_balance_usd"] == 1250
        assert len(manager.executor.get_trade_history()) == 1

    with registry.account(customer_ids[1], 2900) as manager:
        assert manager.executor.get_portfolio()["cash_balance_usd"] == 2900
        assert manager.executor.get_trade_history() == []
        assert manager.get_latest_cycle_report("paper_trading") is None

    restarted = CustomerPortfolioRegistry(str(tmp_path / "customer-portfolios"))
    with restarted.account(customer_ids[0], 1250) as manager:
        assert manager.executor.get_portfolio()["open_position_count"] == 1
        assert len(manager.executor.get_trade_history()) == 1
        assert manager.get_cycle_report("mocked-customer-cycle")["executed_count"] == 1


def _request(app, path, method="GET", *, cookie=None, headers=(), body=b""):
    request_headers = [(b"host", b"testserver")]
    request_headers.extend((key.lower().encode(), value.encode()) for key, value in headers)
    if cookie:
        request_headers.append((b"cookie", cookie.encode()))

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request({
        "type": "http", "app": app, "method": method, "path": path,
        "scheme": "http", "headers": request_headers,
        "client": ("127.0.0.1", 1234), "receive": receive,
    }, receive=receive)


def _register(app, email, balance):
    response = Response()
    data = asyncio.run(register_customer(
        _request(app, "/api/customer/register", "POST", headers=(("origin", "http://testserver"),),
                 body=json.dumps({
                     "email": email, "password": "independent-cycle-test-password",
                     "starting_balance_usd": balance,
                 }).encode()),
        response,
    ))
    sid = response.headers["set-cookie"].split("=", 1)[1].split(";", 1)[0]
    return data, f"{CUSTOMER_SESSION_COOKIE}={sid}"


def test_two_authenticated_customers_run_isolated_cycles_and_retry_concurrently(tmp_path):
    app = FastAPI()
    app.state.customer_accounts = CustomerAccountStore(str(tmp_path / "users.sqlite3"))
    app.state.customer_portfolios = CustomerPortfolioRegistry(str(tmp_path / "portfolios"))
    app.state.central_engine = CentralEngine(
        discovery=MockDiscoveryProvider(), analyst=MarketAnalystAgent(),
        strategy=StrategyLab(), safety_inspector=MockSafetyProvider(datetime.now(timezone.utc)),
        risk_command=RiskCommand(), executor=PaperTradeExecutor(),
    )

    quote_responses = []

    class FakeHttpResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    def mocked_jupiter_get(_url, *, params, **_kwargs):
        input_mint, output_mint, amount = params["inputMint"], params["outputMint"], int(params["amount"])
        if input_mint == WSOL_MINT and output_mint == USDC_MINT:
            in_usd, out_amount = 150.0, 150_000_000
        elif input_mint == USDC_MINT:
            in_usd, out_amount = amount / 1_000_000, amount * 4
        else:
            in_usd, out_amount = amount / 1_000_000 * 0.25, amount // 4
        out_usd = in_usd
        body = {
            "inputMint": input_mint, "outputMint": output_mint,
            "inAmount": str(amount), "outAmount": str(out_amount),
            "inUsdValue": in_usd, "outUsdValue": out_usd,
            "priceImpact": 0.2, "slippageBps": 100, "feeBps": 10,
            "signatureFeeLamports": 5000 if input_mint != WSOL_MINT else 0,
            "prioritizationFeeLamports": 0, "rentFeeLamports": 0,
            "transaction": None,
            "routePlan": [{"swapInfo": {
                "inputMint": input_mint, "outputMint": output_mint,
                "inAmount": str(amount), "outAmount": str(out_amount),
                "label": "Mocked Jupiter route",
            }}],
        }
        quote_responses.append(body)
        return FakeHttpResponse(body)

    app.state_quote_client = JupiterSwapQuoteClient(
        api_key="mocked-test-key", http_get=mocked_jupiter_get,
        minimum_request_interval_seconds=0,
    )
    app.state.customer_quote_provider = JupiterPaperQuoteProvider(app.state_quote_client)
    app.state.customer_market_snapshot_provider = app.state.customer_quote_provider.market_snapshot
    app.state.customer_execution_quote_provider = app.state.customer_quote_provider.execution_quote
    app.state.customer_portfolio_quote_provider = app.state.customer_quote_provider.portfolio_quote

    first, first_cookie = _register(app, "first-e2e@example.test", 1250)
    second, second_cookie = _register(app, "second-e2e@example.test", 2900)

    first_session = get_customer_session(_request(app, "/api/customer/session", cookie=first_cookie), Response())
    second_session = get_customer_session(_request(app, "/api/customer/session", cookie=second_cookie), Response())

    def run_cycle(cookie, csrf_token, key, target_customer_id=None):
        body = json.dumps({"customer_id": target_customer_id}).encode() if target_customer_id else b"{}"
        return run_customer_paper_cycle(
            _request(
                app, "/api/customer/paper-cycle", "POST", cookie=cookie,
                headers=(("origin", "http://testserver"),
                         ("x-csrf-token", csrf_token),
                         ("idempotency-key", key)),
                body=body,
            ), Response(),
        )

    first_key = "first-customer-cycle-idempotency-01"
    second_key = "second-customer-cycle-idempotency-02"
    # A hostile body account ID is ignored; the identity comes from the cookie.
    with ThreadPoolExecutor(max_workers=2) as workers:
        same_customer = list(workers.map(
            lambda _: run_cycle(first_cookie, first_session["csrf_token"], first_key, second["customer_id"]),
            range(2),
        ))
    second_cycle = run_cycle(second_cookie, second_session["csrf_token"], second_key)

    first_portfolio = get_customer_portfolio(_request(app, "/api/customer/portfolio", cookie=first_cookie), Response())
    second_portfolio = get_customer_portfolio(_request(app, "/api/customer/portfolio", cookie=second_cookie), Response())
    assert first["customer_id"] != second["customer_id"]
    assert all(item["customer_id"] == first["customer_id"] for item in same_customer)
    assert same_customer[0]["data"]["cycle_id"] == same_customer[1]["data"]["cycle_id"]
    assert sorted(item["idempotent_replay"] for item in same_customer) == [False, True]
    assert second_cycle["customer_id"] == second["customer_id"]
    assert same_customer[0]["data"]["executed_count"] == 1
    assert second_cycle["data"]["executed_count"] == 1
    assert len(first_portfolio["data"]["trade_history"]) == 1
    assert len(second_portfolio["data"]["trade_history"]) == 1
    assert first_portfolio["data"]["cash_balance_usd"] < 1250
    assert second_portfolio["data"]["cash_balance_usd"] < 2900

    restarted = CustomerPortfolioRegistry(str(tmp_path / "portfolios"))
    with restarted.account(first["customer_id"], 1250) as manager:
        assert len(manager.executor.get_trade_history()) == 1
        assert manager.executor.get_portfolio()["starting_balance_usd"] == 1250
    with restarted.account(second["customer_id"], 2900) as manager:
        assert len(manager.executor.get_trade_history()) == 1
        assert manager.executor.get_portfolio()["starting_balance_usd"] == 2900
    assert quote_responses


def test_unknown_safety_and_risk_rejection_never_call_execution_quote(tmp_path):
    class UnknownSafety:
        def inspect(self, mint, pool_inventory=None):
            return {
                "token_address": mint, "status": "UNKNOWN",
                "mint_authority_revoked": True, "freeze_authority_revoked": True,
                "lp_locked_or_burned": None, "honeypot_check_passed": None,
                "checks": {}, "evidence": {"pool_inventory": pool_inventory},
            }

    for safety in (UnknownSafety(), MockSafetyProvider(datetime.now(timezone.utc))):
        executor = PaperTradeExecutor(starting_balance_usd=2000)
        manager = PortfolioManager(executor, database_path=str(tmp_path / f"blocked-{id(safety)}.sqlite3"))
        engine = CentralEngine(
            discovery=MockDiscoveryProvider(), analyst=MarketAnalystAgent(),
            strategy=StrategyLab(), safety_inspector=safety,
            risk_command=RiskCommand(), executor=executor, portfolio_manager=manager,
        )
        now = datetime.now(timezone.utc)
        execution_calls = []
        impact = 0.1 if isinstance(safety, UnknownSafety) else 1.5
        report = engine.run_cycle(
            execute_paper=True, now=now,
            market_snapshot_provider=lambda token, signal: {
                "chain": "solana", "token_address": token["token_address"],
                "observed_at": now.isoformat(), "retrieved_at": now.isoformat(),
                "price_usd": 0.25, "liquidity_usd": 50000,
                "slippage_pct": 0.1, "price_impact_pct": impact,
            },
            execution_quote_provider=lambda *_args: execution_calls.append(True),
        )
        assert report["executed_count"] == 0
        assert executor.get_trade_history() == []
        assert execution_calls == []
        if isinstance(safety, UnknownSafety):
            assert report["results"][0]["blocked_at"] == "token_safety"
        else:
            assert report["results"][0]["stages"]["risk"]["decision"] == "REJECT"


def test_jupiter_outage_blocks_candidate_without_creating_trade(tmp_path):
    import httpx

    def unavailable(*_args, **_kwargs):
        raise httpx.ConnectError("provider offline")

    client = JupiterSwapQuoteClient(
        api_key="mocked-test-key", http_get=unavailable,
        minimum_request_interval_seconds=0,
    )
    provider = JupiterPaperQuoteProvider(client)
    executor = PaperTradeExecutor(starting_balance_usd=1000)
    manager = PortfolioManager(executor, database_path=str(tmp_path / "provider-outage.sqlite3"))
    engine = CentralEngine(
        discovery=MockDiscoveryProvider(), analyst=MarketAnalystAgent(),
        strategy=StrategyLab(), safety_inspector=MockSafetyProvider(datetime.now(timezone.utc)),
        risk_command=RiskCommand(), executor=executor, portfolio_manager=manager,
    )

    report = engine.run_cycle(
        execute_paper=True, market_snapshot_provider=provider.market_snapshot,
        execution_quote_provider=provider.execution_quote,
    )

    assert report["executed_count"] == 0
    assert executor.get_trade_history() == []
    assert report["results"][0]["blocked_at"] == "risk"
    assert "Jupiter quote request failed" in report["results"][0]["reason"]


def test_concurrent_entries_cannot_spend_the_same_customer_cash_twice(tmp_path):
    registry = CustomerPortfolioRegistry(str(tmp_path / "single-account"))
    customer_id = "68045848-97cd-4844-a02a-0e459ddaf223"
    now = datetime.now(timezone.utc)

    def spend(key):
        try:
            with registry.account(customer_id, 100) as manager:
                manager.open_position(
                    risk_approval={
                        "decision": "APPROVE", "approved": True,
                        "execution_authorized": False, "token_address": MINT,
                        "position": {"notional_usd": 80, "reference_entry_price_usd": 1.0},
                    },
                    execution_quote={
                        "chain": "solana", "token_address": MINT,
                        "observed_at": now.isoformat(), "price_usd": 1.0,
                        "slippage_pct": 0.1, "fee_pct": 0.1,
                        "network_fee_usd": 0.01, "token_decimals": 9,
                    },
                    idempotency_key=key,
                    exit_plan={"stop_loss_pct": 10, "take_profit_pct": 20,
                               "maximum_holding_minutes": 60},
                    now=now,
                )
            return "executed"
        except TradeExecutorError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(spend, ("concurrent-entry-alpha", "concurrent-entry-beta")))

    with registry.account(customer_id, 100) as manager:
        assert sum(result == "executed" for result in results) == 1
        assert len(manager.executor.get_trade_history()) == 1
        assert manager.executor.get_portfolio()["cash_balance_usd"] >= 0
        assert any("Insufficient" in result for result in results)
