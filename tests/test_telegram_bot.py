import asyncio
import json
from pathlib import Path

import httpx
import pytest

import telegram_bot


TOKEN = "test-token-value"
TELEGRAM_URL = "https://telegram.test"
BACKEND_URL = "http://nexus.test"


def test_env_example_does_not_grant_telegram_admin_access_by_default():
    example = Path(__file__).resolve().parents[1] / ".env.example"
    line = next(line for line in example.read_text().splitlines() if line.startswith("TELEGRAM_ADMIN_IDS="))
    assert line == "TELEGRAM_ADMIN_IDS="


def update(command, user_id=123, *, chat_type="private"):
    return {
        "message": {
            "text": command,
            "from": {"id": user_id},
            "chat": {"id": user_id, "type": chat_type},
        },
    }


def run_handle(command, *, backend_response=None, user_id=123, admin_ids=None,
               backend_error=None, chat_type="private",
               authenticated_owner=False):
    requested_backend = []
    sent_messages = []

    async def runner():
        async def telegram_handler(request):
            sent_messages.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})

        async def backend_handler(request):
            requested_backend.append(request.url.path)
            if backend_error:
                raise backend_error
            if request.url.path == "/api/auth/session":
                return httpx.Response(
                    200, json={"authenticated": authenticated_owner},
                    headers=(
                        {"set-cookie": "nexus_owner_session=owner-session; Path=/; HttpOnly"}
                        if authenticated_owner else {}
                    ),
                )
            if request.url.path in {
                "/api/portfolio", "/api/performance", "/api/owner/paper-cycle",
            }:
                assert "nexus_owner_session=owner-session" in request.headers.get("cookie", "")
            return backend_response(request) if callable(backend_response) else httpx.Response(
                200, json=backend_response,
            )

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(telegram_handler)) as telegram,
            httpx.AsyncClient(transport=httpx.MockTransport(backend_handler)) as backend,
        ):
            await telegram_bot.handle(
                telegram,
                update(command, user_id, chat_type=chat_type),
                backend_client=backend,
                admin_ids=admin_ids,
                token=TOKEN,
                telegram_api_base=TELEGRAM_URL,
                backend_base_url=BACKEND_URL,
            )

    asyncio.run(runner())
    return sent_messages, requested_backend


def test_public_status_and_market_commands_report_backend_data():
    status = {
        "status": "available",
        "data": {
            "backend": "available", "trading_mode": "paper",
            "live_execution_enabled": False,
            "binance_stream": {"connected": True},
            "capabilities": {
                "discovery": "not_yet_run", "safety": "not_yet_run",
                "performance": "not_yet_run",
            },
        },
    }
    messages, paths = run_handle("/status", backend_response=status)
    assert "Mode: paper" in messages[0]["text"]
    assert "Live execution: disabled" in messages[0]["text"]
    assert paths == ["/api/status"]

    market = {
        "status": "available", "source": "Binance WebSocket market stream",
        "data": {"tickers": [{
            "symbol": "BTCUSDT", "price": "64000.5",
            "price_change_percent": "1.2", "timestamp": "2026-12-10T12:00:00Z",
        }]},
    }
    messages, paths = run_handle("/market", backend_response=market)
    assert "BTCUSDT: 64000.5 · 1.2%" in messages[0]["text"]
    assert "2026-12-10T12:00:00Z" in messages[0]["text"]
    assert paths == ["/api/market"]


def test_not_yet_run_discovery_and_safety_are_reported_without_triggering_them():
    not_run = {"status": "not_yet_run", "data": None, "reason": "not retained"}
    for command, phrase, endpoint in (
        ("/discovery", "has not run", "/api/discovery"),
        ("/safety", "have not been retained", "/api/safety"),
    ):
        messages, paths = run_handle(command, backend_response=not_run)
        assert phrase in messages[0]["text"]
        assert "does not trigger" in messages[0]["text"]
        assert paths == [endpoint]


def test_retained_safety_results_keep_unknown_state_explicit():
    response = {"status": "available", "data": [{
        "token_address": "MintExample", "status": "UNKNOWN",
    }]}
    messages, _ = run_handle("/safety", backend_response=response)
    assert "MintExample: UNKNOWN" in messages[0]["text"]


@pytest.mark.parametrize("response", [
    httpx.Response(503, json={"detail": {"reason": "internal detail"}}),
    httpx.Response(200, json={"wrong": "schema"}),
])
def test_backend_unavailable_and_malformed_response_are_safe(response):
    messages, _ = run_handle("/market", backend_response=lambda _request: response)
    assert messages[0]["text"] == telegram_bot.BACKEND_UNAVAILABLE
    assert "internal detail" not in messages[0]["text"]


def test_backend_timeout_is_handled_without_exposing_exception():
    messages, _ = run_handle("/status", backend_error=httpx.ReadTimeout("secret url"))
    assert messages[0]["text"] == telegram_bot.BACKEND_UNAVAILABLE
    assert "secret url" not in messages[0]["text"]


def test_admin_portfolio_and_performance_are_available_only_to_allowlisted_user():
    portfolio = {"status": "available", "data": {
        "mode": "paper",
        "starting_balance_usd": 2000.0,
        "configured_starting_balance_usd": 2000.0,
        "paper_balance_usd": 2000.0,
        "equity_usd": 2000.0, "equity_status": "available",
        "open_position_count": 0, "trade_history_count": 2,
        "baseline_adjustment_count": 1, "net_baseline_adjustment_usd": 1000.0,
        "open_positions": [],
    }}
    messages, paths = run_handle(
        "/portfolio", backend_response=portfolio, user_id=987,
        admin_ids=frozenset({987}), authenticated_owner=True,
    )
    assert "Account starting balance: 2000.0 USD" in messages[0]["text"]
    assert "Configured starting balance (.env): 2000.0 USD" in messages[0]["text"]
    assert "Paper balance: 2000.0 USD" in messages[0]["text"]
    assert "Baseline adjustments: 1 (1000.0 USD, excluded from P&L)" in messages[0]["text"]
    assert paths == ["/api/auth/session", "/api/portfolio"]

    performance = {"status": "available", "cycle_id": "cycle-2", "data": {
        "status": "COMPLETE",
        "summary": {
            "starting_balance_usd": 2000.0,
            "cash_balance_usd": 2005.25,
            "total_equity_usd": 2005.25,
            "realized_pnl_usd": 5.25,
        },
        "data_integrity": {"passed": True},
    }}
    messages, paths = run_handle(
        "/performance", backend_response=performance, user_id=987,
        admin_ids=frozenset({987}), authenticated_owner=True,
    )
    assert "Starting balance: 2000.0 USD" in messages[0]["text"]
    assert "Cash balance: 2005.25 USD" in messages[0]["text"]
    assert "5.25 USD" in messages[0]["text"]
    assert "Data integrity: passed" in messages[0]["text"]
    assert paths == ["/api/auth/session", "/api/performance"]


def test_admin_cycle_command_reads_retained_paper_decisions_without_starting_cycle():
    report = {"status": "available", "data": {
        "cycle_id": "paper-cycle-1", "cycle_type": "paper_trading",
        "started_at": "2026-12-10T12:00:00+00:00",
        "finished_at": "2026-12-10T12:00:05+00:00",
        "executed_count": 0, "blocked_count": 1,
        "results": [{
            "token_address": "MintExample", "status": "BLOCKED",
            "stages": {
                "strategy": {"signal": "BUY_CANDIDATE"},
                "token_safety": {"status": "UNKNOWN"},
                "risk": {"decision": "REJECT", "reasons": ["unknown_safety"]},
            },
        }],
    }}
    messages, paths = run_handle(
        "/cycle", backend_response=report, user_id=987,
        admin_ids=frozenset({987}), authenticated_owner=True,
    )
    assert "MintExample" in messages[0]["text"]
    assert "safety UNKNOWN" in messages[0]["text"]
    assert "does not trigger analysis or execution" in messages[0]["text"]
    assert paths == ["/api/auth/session", "/api/owner/paper-cycle"]


@pytest.mark.parametrize("command", ["/portfolio", "/performance", "/cycle"])
def test_unauthorized_admin_command_is_rejected_before_backend_request(command):
    messages, paths = run_handle(
        command, backend_response={"status": "available", "data": {}},
        user_id=654, admin_ids=frozenset({987}),
    )
    assert "restricted" in messages[0]["text"]
    assert paths == []


def test_allowlisted_telegram_user_still_needs_backend_owner_auth():
    response = {"status": "available", "data": {"paper_balance_usd": 999999}}
    messages, paths = run_handle(
        "/portfolio", backend_response=response, user_id=987,
        admin_ids=frozenset({987}),
    )
    assert "not configured or is unavailable" in messages[0]["text"]
    assert "/api/portfolio" not in paths
    assert paths == ["/api/auth/session"]


def test_missing_telegram_configuration_and_admin_allowlist_fail_closed(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="TELEGRAM_BOT_TOKEN is not configured"):
        telegram_bot.get_telegram_token()

    monkeypatch.delenv("TELEGRAM_ADMIN_IDS", raising=False)
    assert telegram_bot.get_admin_ids() == frozenset()


@pytest.mark.parametrize("command", ["/start", "/help", "/about"])
def test_existing_bot_commands_still_work_without_backend_request(command):
    messages, paths = run_handle(command)
    assert messages
    assert paths == []


def test_group_messages_are_ignored_and_do_not_call_backend():
    messages, paths = run_handle("/status", chat_type="group")
    assert messages == []
    assert paths == []


def test_api_client_only_allows_read_only_endpoint_names():
    async def runner():
        async with httpx.AsyncClient() as client:
            assert await telegram_bot.fetch_backend(
                client, "../portfolio", base_url=BACKEND_URL,
            ) is None

    asyncio.run(runner())
