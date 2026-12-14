import asyncio
import json
import stat
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI, HTTPException, Response
from starlette.requests import Request

from api.customer import (
    CUSTOMER_SESSION_COOKIE,
    get_customer_portfolio,
    get_customer_performance,
    get_customer_discovery,
    get_customer_session,
    login_customer,
    logout_customer,
    register_customer,
    router,
    run_customer_paper_cycle,
    run_customer_paper_order,
    run_customer_intelligence_cycle,
    get_customer_paper_cycle,
    set_customer_starting_balance,
)
from api.customer_accounts import CustomerAccountStore, CustomerPortfolioRegistry
from api.owner_auth import OwnerDeviceStore, SESSION_COOKIE_NAME
from agents.central_engine import CentralEngine


ORIGIN = "http://testserver"


def seed_simulated_paper_trade(manager, mint):
    now = datetime.now(timezone.utc)
    return manager.open_position(
        risk_approval={
            "decision": "APPROVE", "approved": True,
            "execution_authorized": False, "token_address": mint,
            "position": {"notional_usd": 100, "reference_entry_price_usd": 1.0},
        },
        execution_quote={
            "chain": "solana", "token_address": mint,
            "observed_at": now.isoformat(), "price_usd": 1.0,
            "slippage_pct": 0.1, "fee_pct": 0.1, "network_fee_usd": 0.01,
            "token_decimals": 6,
        },
        idempotency_key=f"test-{mint}",
        exit_plan={"stop_loss_pct": 10, "take_profit_pct": 20, "maximum_holding_minutes": 60},
        strategy_id="test-paper-strategy", now=now,
    )


def make_app(tmp_path):
    app = FastAPI()
    app.include_router(router)
    app.state.customer_accounts = CustomerAccountStore(str(tmp_path / "users.sqlite3"))
    app.state.customer_portfolios = CustomerPortfolioRegistry(str(tmp_path / "portfolios"))
    return app


def make_request(app, path, method="GET", *, cookie=None, headers=(), body=b""):
    request_headers = [(b"host", b"testserver")]
    request_headers.extend((key.lower().encode(), value.encode()) for key, value in headers)
    if cookie:
        request_headers.append((b"cookie", cookie.encode()))
    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}
    scope = {
        "type": "http", "app": app, "method": method, "path": path,
        "scheme": "http", "headers": request_headers, "client": ("127.0.0.1", 1234),
        "receive": receive,
    }
    return Request(scope, receive=receive)


def register(app, email, balance):
    response = Response()
    result = asyncio.run(register_customer(
        make_request(
            app, "/api/customer/register", "POST",
            headers=(("origin", ORIGIN),),
            body=json.dumps({
                "email": email, "password": "long-test-password-123",
                "starting_balance_usd": balance,
            }).encode(),
        ),
        response,
    ))
    session_id = response.headers["set-cookie"].split("=", 1)[1].split(";", 1)[0]
    return result, f"{CUSTOMER_SESSION_COOKIE}={session_id}", session_id


def test_customer_registration_creates_persistent_isolated_paper_accounts(tmp_path):
    app = make_app(tmp_path)
    first, first_cookie, first_session = register(app, "one@example.test", 1250)
    second, second_cookie, _ = register(app, "two@example.test", 2900)

    with app.state.customer_portfolios.account(first["customer_id"], 1250) as manager:
        seeded_trade = seed_simulated_paper_trade(manager, "CustomerOneMint")

    first_portfolio = get_customer_portfolio(make_request(app, "/api/customer/portfolio", cookie=first_cookie), Response())
    second_portfolio = get_customer_portfolio(make_request(app, "/api/customer/portfolio", cookie=second_cookie), Response())

    assert first["customer_id"] != second["customer_id"]
    assert first_portfolio["customer_id"] == first["customer_id"]
    assert second_portfolio["customer_id"] == second["customer_id"]
    assert first_portfolio["data"]["cash_balance_usd"] == pytest.approx(
        1250 - seeded_trade["order"]["total_cost_usd"], abs=1e-7,
    )
    assert second_portfolio["data"]["cash_balance_usd"] == 2900
    assert first_portfolio["live_execution_enabled"] is False
    assert second_portfolio["live_execution_enabled"] is False
    assert len(first_portfolio["data"]["trade_history"]) == 1
    assert second_portfolio["data"]["trade_history"] == []
    first_performance = get_customer_performance(
        make_request(app, "/api/customer/performance", cookie=first_cookie), Response(),
    )
    second_performance = get_customer_performance(
        make_request(app, "/api/customer/performance", cookie=second_cookie), Response(),
    )
    assert first_performance["data"]["summary"]["starting_balance_usd"] == 1250
    assert second_performance["data"]["summary"]["starting_balance_usd"] == 2900
    assert len(list((tmp_path / "portfolios").glob("*.sqlite3"))) == 2
    assert stat.S_IMODE((tmp_path / "users.sqlite3").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "portfolios").stat().st_mode) == 0o700
    assert all(
        stat.S_IMODE(path.stat().st_mode) == 0o600
        for path in (tmp_path / "portfolios").glob("*.sqlite3")
    )

    restored_store = CustomerAccountStore(str(tmp_path / "users.sqlite3"))
    assert restored_store.get_session(first_session)["customer_id"] == first["customer_id"]
    restarted_registry = CustomerPortfolioRegistry(str(tmp_path / "portfolios"))
    with restarted_registry.account(first["customer_id"], 1250) as restored_manager:
        assert restored_manager.executor.cash_balance_usd == pytest.approx(
            first_portfolio["data"]["cash_balance_usd"], abs=1e-7,
        )
        assert restored_manager.executor.get_portfolio()["open_position_count"] == 1
        assert len(restored_manager.executor.get_trade_history()) == 1


def test_customer_routes_require_customer_session_and_do_not_grant_owner_access(tmp_path):
    app = make_app(tmp_path)
    try:
        get_customer_portfolio(make_request(app, "/api/customer/portfolio"), Response())
        raise AssertionError("Unauthenticated customer portfolio read was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 401

    owner_store = OwnerDeviceStore(tmp_path / "owner-auth.sqlite3")
    owner_code = owner_store.issue_enrollment_code()
    owner_credential, _, _ = owner_store.enroll(owner_code)
    try:
        get_customer_portfolio(
            make_request(
                app, "/api/customer/portfolio",
                cookie=f"{SESSION_COOKIE_NAME}={owner_credential}",
            ),
            Response(),
        )
        raise AssertionError("Owner session was accepted as a customer session.")
    except HTTPException as exc:
        assert exc.status_code == 401

    _, customer_cookie, _ = register(app, "not-owner@example.test", 900)
    from api.owner import get_owner_portfolio
    try:
        get_owner_portfolio(make_request(app, "/api/owner/portfolio", cookie=customer_cookie))
        raise AssertionError("Customer session was accepted as an owner session.")
    except HTTPException as exc:
        assert exc.status_code == 401


def test_customer_session_rotation_login_logout_and_csrf_protection(tmp_path):
    app = make_app(tmp_path)
    customer, cookie, session_id = register(app, "secure@example.test", 1500)
    session_data = get_customer_session(
        make_request(app, "/api/customer/session", cookie=cookie), Response(),
    )
    assert session_data["authenticated"] is True
    assert session_data["customer_id"] == customer["customer_id"]
    assert session_data["csrf_token"]

    response = Response()
    logged_in = asyncio.run(login_customer(
        make_request(
            app, "/api/customer/login", "POST", headers=(("origin", ORIGIN),),
            body=json.dumps({"email": "secure@example.test", "password": "long-test-password-123"}).encode(),
        ), response,
    ))
    assert logged_in["authenticated"] is True

    try:
        logout_customer(make_request(
            app, "/api/customer/logout", "POST", cookie=cookie,
            headers=(("origin", ORIGIN), ("x-csrf-token", "wrong")),
        ), Response())
        raise AssertionError("Invalid CSRF token was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 403

    logout_customer(make_request(
        app, "/api/customer/logout", "POST", cookie=cookie,
        headers=(("origin", ORIGIN), ("x-csrf-token", session_data["csrf_token"])),
    ), Response())
    assert app.state.customer_accounts.get_session(session_id) is None


def test_selected_customer_paper_order_is_rechecked_against_current_discovery_and_idempotent(tmp_path):
    class EmptyDiscovery:
        def discover(self):
            return []

    app = make_app(tmp_path)
    app.state.central_engine = CentralEngine(discovery=EmptyDiscovery())
    customer, cookie, _ = register(app, "order-request@example.test", 1500)
    session = get_customer_session(make_request(app, "/api/customer/session", cookie=cookie), Response())
    token = "11111111111111111111111111111111"

    def submit(token_address, key):
        return asyncio.run(run_customer_paper_order(
            make_request(
                app, "/api/customer/paper-order", "POST", cookie=cookie,
                headers=(("origin", ORIGIN), ("x-csrf-token", session["csrf_token"]), ("idempotency-key", key)),
                body=json.dumps({"token_address": token_address}).encode(),
            ), Response(),
        ))

    result = submit(token, "selected-token-order-key-1")
    assert result["customer_id"] == customer["customer_id"]
    assert result["live_execution_enabled"] is False
    assert result["data"]["executed_count"] == 0
    assert result["data"]["results"][0]["blocked_at"] == "discovery"
    assert "not present in the current discovery" in result["data"]["results"][0]["reason"]

    replay = submit(token, "selected-token-order-key-1")
    assert replay["idempotent_replay"] is True
    try:
        submit("So11111111111111111111111111111111111111112", "selected-token-order-key-1")
        raise AssertionError("Idempotency key was reused for a different selected token.")
    except HTTPException as exc:
        assert exc.status_code == 409


def test_customer_paper_order_mocked_provider_journey_executes_only_after_risk_approval(tmp_path):
    """Mocked providers exercise the complete selected-token flow without live external calls."""
    token = "11111111111111111111111111111111"
    pair = "22222222222222222222222222222222"
    observed_at = datetime.now(timezone.utc).isoformat()

    class Discovery:
        def discover(self):
            return [{
                "token_address": token,
                "pool_inventory": {
                    "source": "MOCKED_TEST_PROVIDER", "coverage_complete": False,
                    "pools": [{
                        "pair_address": pair, "chain": "solana", "token_address": token,
                        "token_symbol": "TEST", "token_name": "Mock test token",
                        "price_usd": 1.0, "liquidity_usd": 1_000_000.0,
                        "volume_24h_usd": 100_000.0, "received_at": observed_at,
                    }],
                },
            }]

    class Analyst:
        def analyze(self, market):
            return {"status": "ANALYZED", "token_address": market["token_address"]}

    class Strategy:
        def evaluate_token(self, market):
            return {
                "signal": "BUY_CANDIDATE", "score": 95.0,
                "strategy_id": "mocked_test_strategy", "token_address": market["token_address"],
                "chain": "solana", "reference_price_usd": 1.0,
                "exit_plan": {"stop_loss_pct": 10.0, "take_profit_pct": 20.0, "maximum_holding_minutes": 60},
            }

    class Safety:
        def inspect(self, mint_address, pool_inventory=None):
            checks = {
                key: {"value": True, "status": "PASS"}
                for key in (
                    "mint_authority_revoked", "freeze_authority_revoked",
                    "lp_locked_or_burned", "honeypot_check_passed", "token2022_extensions",
                )
            }
            return {
                "token_address": mint_address, "status": "PASS",
                "execution_safety_verified": True, "checked_at": datetime.now(timezone.utc).isoformat(),
                "mint_authority_revoked": True, "freeze_authority_revoked": True,
                "lp_locked_or_burned": True, "honeypot_check_passed": True,
                "checks": checks,
            }

    app = make_app(tmp_path)
    app.state.central_engine = CentralEngine(discovery=Discovery(), analyst=Analyst(), strategy=Strategy(), safety_inspector=Safety())
    app.state.customer_market_snapshot_provider = lambda *_: {
        "chain": "solana", "token_address": token, "observed_at": datetime.now(timezone.utc).isoformat(),
        "price_usd": 1.0, "liquidity_usd": 1_000_000.0, "slippage_pct": 0.1,
        "price_impact_pct": 0.1,
    }
    app.state.customer_execution_quote_provider = lambda *_: {
        "chain": "solana", "token_address": token, "observed_at": datetime.now(timezone.utc).isoformat(),
        "price_usd": 1.0, "slippage_pct": 0.1, "fee_pct": 0.1,
        "network_fee_usd": 0.01, "token_decimals": 6,
    }
    customer, cookie, _ = register(app, "mock-order@example.test", 1000)
    session = get_customer_session(make_request(app, "/api/customer/session", cookie=cookie), Response())
    response = asyncio.run(run_customer_paper_order(make_request(
        app, "/api/customer/paper-order", "POST", cookie=cookie,
        headers=(("origin", ORIGIN), ("x-csrf-token", session["csrf_token"]), ("idempotency-key", "mocked-order-request-0001")),
        body=json.dumps({"token_address": token}).encode(),
    ), Response()))

    result = response["data"]["results"][0]
    assert response["customer_id"] == customer["customer_id"]
    assert response["mode"] == "paper" and response["live_execution_enabled"] is False
    assert result["stages"]["token_safety"]["status"] == "PASS"
    assert result["stages"]["risk"]["decision"] == "APPROVE"
    assert result["stages"]["risk"]["execution_authorized"] is False
    assert result["stages"]["execution"]["status"] == "FILLED"
    with app.state.customer_portfolios.account(customer["customer_id"], 1000) as manager:
        assert len(manager.executor.get_trade_history()) == 1


def test_customer_discovery_cycle_is_account_scoped_idempotent_and_never_executes(tmp_path):
    class EmptyDiscovery:
        def discover(self):
            return []

    app = make_app(tmp_path)
    app.state.central_engine = CentralEngine(discovery=EmptyDiscovery())
    first, first_cookie, _ = register(app, "discovery-one@example.test", 1000)
    second, second_cookie, _ = register(app, "discovery-two@example.test", 2000)
    session = get_customer_session(make_request(app, "/api/customer/session", cookie=first_cookie), Response())
    assert get_customer_discovery(make_request(app, "/api/customer/discovery", cookie=first_cookie), Response())["status"] == "not_yet_run"

    def run(cookie, csrf, key):
        return run_customer_intelligence_cycle(make_request(
            app, "/api/customer/intelligence-cycle", "POST", cookie=cookie,
            headers=(("origin", ORIGIN), ("x-csrf-token", csrf), ("idempotency-key", key)),
        ), Response())

    result = run(first_cookie, session["csrf_token"], "customer-discovery-request-01")
    replay = run(first_cookie, session["csrf_token"], "customer-discovery-request-01")
    assert result["customer_id"] == first["customer_id"]
    assert result["trading_executed"] is False
    assert result["live_execution_enabled"] is False
    assert replay["idempotent_replay"] is True
    assert replay["data"]["cycle_id"] == result["data"]["cycle_id"]
    assert get_customer_discovery(make_request(app, "/api/customer/discovery", cookie=first_cookie), Response())["status"] == "available"
    assert get_customer_discovery(make_request(app, "/api/customer/discovery", cookie=second_cookie), Response())["status"] == "not_yet_run"
    assert first["customer_id"] != second["customer_id"]


def test_customer_starting_balance_adjustment_is_explicit_and_account_scoped(tmp_path):
    app = make_app(tmp_path)
    customer, cookie, _ = register(app, "adjust@example.test", 1000)
    other_customer, other_cookie, _ = register(app, "other-adjust@example.test", 2400)
    session = get_customer_session(
        make_request(app, "/api/customer/session", cookie=cookie), Response(),
    )
    response = asyncio.run(set_customer_starting_balance(
        make_request(
            app, "/api/customer/portfolio/starting-balance", "POST", cookie=cookie,
            headers=(("origin", ORIGIN), ("x-csrf-token", session["csrf_token"])),
            body=json.dumps({
                "starting_balance_usd": 1750,
                # A submitted target ID must never redirect the write to another account.
                "customer_id": other_customer["customer_id"],
            }).encode(),
        ), Response(),
    ))
    assert response["configured_starting_balance_usd"] == 1750
    portfolio = get_customer_portfolio(make_request(
        app, "/api/customer/portfolio", cookie=cookie,
    ), Response())
    assert portfolio["customer_id"] == customer["customer_id"]
    assert portfolio["data"]["cash_balance_usd"] == 1750
    other_portfolio = get_customer_portfolio(make_request(
        app, "/api/customer/portfolio", cookie=other_cookie,
    ), Response())
    assert other_portfolio["data"]["cash_balance_usd"] == 2400
    assert other_portfolio["customer_id"] == other_customer["customer_id"]


def test_customer_paper_cycle_and_report_are_scoped_to_authenticated_account(tmp_path):
    app = make_app(tmp_path)

    class EmptyDiscovery:
        def discover(self):
            return []

    app.state.central_engine = CentralEngine(discovery=EmptyDiscovery())
    first, cookie, _ = register(app, "cycle-one@example.test", 1000)
    second, other_cookie, _ = register(app, "cycle-two@example.test", 2000)
    session = get_customer_session(
        make_request(app, "/api/customer/session", cookie=cookie), Response(),
    )

    result = run_customer_paper_cycle(
        make_request(
            app, "/api/customer/paper-cycle", "POST", cookie=cookie,
            headers=(("origin", ORIGIN), ("x-csrf-token", session["csrf_token"]),
                     ("idempotency-key", "customer-cycle-request-0001")),
        ), Response(),
    )
    retried = run_customer_paper_cycle(
        make_request(
            app, "/api/customer/paper-cycle", "POST", cookie=cookie,
            headers=(("origin", ORIGIN), ("x-csrf-token", session["csrf_token"]),
                     ("idempotency-key", "customer-cycle-request-0001")),
        ), Response(),
    )
    first_report = get_customer_paper_cycle(
        make_request(app, "/api/customer/paper-cycle", cookie=cookie), Response(),
    )
    second_report = get_customer_paper_cycle(
        make_request(app, "/api/customer/paper-cycle", cookie=other_cookie), Response(),
    )

    assert result["customer_id"] == first["customer_id"]
    assert result["live_execution_enabled"] is False
    assert result["idempotent_replay"] is False
    assert retried["idempotent_replay"] is True
    assert retried["data"]["cycle_id"] == result["data"]["cycle_id"]
    assert first_report["status"] == "available"
    assert first_report["data"]["cycle_type"] == "paper_trading"
    assert second_report["status"] == "not_yet_run"
    assert second_report["data"] is None
