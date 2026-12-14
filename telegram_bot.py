"""Telegram polling client for the existing read-only NEXUS API."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
from dotenv import load_dotenv


load_dotenv()

TELEGRAM_API_BASE = "https://api.telegram.org"
DEFAULT_NEXUS_API_BASE = "http://127.0.0.1:8000"
PUBLIC_COMMANDS = {"/status", "/market", "/discovery", "/safety"}
ADMIN_COMMANDS = {"/portfolio", "/performance", "/cycle"}
READ_ONLY_ENDPOINTS = {
    "/status", "/market", "/discovery", "/safety",
    "/portfolio", "/performance", "/owner/paper-cycle",
}
BACKEND_UNAVAILABLE = "NEXUS backend is currently unavailable. Please try again later."


def get_telegram_token() -> str:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured.")
    return token


def get_admin_ids() -> frozenset[int]:
    """Parse a comma-separated allowlist. Invalid entries never grant access."""
    values = os.getenv("TELEGRAM_ADMIN_IDS", "")
    result = set()
    for value in values.split(","):
        value = value.strip()
        if value.isdecimal():
            result.add(int(value))
    return frozenset(result)


def nexus_api_base() -> str:
    return os.getenv("NEXUS_API_BASE_URL", DEFAULT_NEXUS_API_BASE).rstrip("/")


async def reply(client: httpx.AsyncClient, chat_id: int, text: str, *, token: str | None = None):
    token = token or get_telegram_token()
    response = await client.post(
        f"{TELEGRAM_API_BASE}/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text[:4000]},
    )
    response.raise_for_status()


async def fetch_backend(
    client: httpx.AsyncClient,
    endpoint: str,
    *,
    base_url: str | None = None,
) -> dict[str, Any] | None:
    endpoint = endpoint.lstrip("/")
    if f"/{endpoint}" not in READ_ONLY_ENDPOINTS:
        return None
    url = f"{(base_url or nexus_api_base()).rstrip('/')}/api/{endpoint}"
    try:
        response = await client.get(url)
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("status"), str)
        or "data" not in payload
    ):
        return None
    return payload


async def ensure_owner_session(
    client: httpx.AsyncClient,
    *,
    base_url: str | None = None,
) -> bool:
    """Allow private reads only when the client already has an owner session."""
    base = (base_url or nexus_api_base()).rstrip("/")
    try:
        session_response = await client.get(f"{base}/api/auth/session")
        session_response.raise_for_status()
        session = session_response.json()
        if isinstance(session, dict) and session.get("authenticated") is True:
            return True
        return False
    except (httpx.HTTPError, ValueError):
        return False


def _text(value: Any, fallback: str = "unknown") -> str:
    if value is None or isinstance(value, (dict, list)):
        return fallback
    return str(value).replace("\n", " ").strip()[:160] or fallback


def _market_message(payload: dict[str, Any]) -> str:
    if payload["status"] == "unavailable":
        return BACKEND_UNAVAILABLE
    data = payload.get("data")
    if not isinstance(data, dict):
        return "Market data is not available from the backend right now."
    tickers = data.get("tickers")
    if not isinstance(tickers, list) or not tickers:
        stream = "connected" if data.get("stream_connected") else "not connected"
        return f"No cached market quotes are available yet. Binance stream is {stream}."
    lines = [f"NEXUS market · {_text(payload.get('source'), 'source unavailable')}\n"]
    for ticker in tickers[:8]:
        if not isinstance(ticker, dict):
            continue
        symbol = _text(ticker.get("symbol"), "unknown symbol")
        price = _text(ticker.get("price"), "unavailable")
        change = ticker.get("price_change_percent")
        change_text = f" · {change}%" if isinstance(change, (str, int, float)) else ""
        timestamp = _text(ticker.get("timestamp"), "time unavailable")
        lines.append(f"{symbol}: {price}{change_text} · {timestamp}")
    if len(lines) == 1:
        return "Market endpoint returned no usable cached quotes."
    if payload["status"] == "degraded":
        lines.append("Market stream is degraded; these are cached events.")
    return "\n".join(lines)


def _status_message(payload: dict[str, Any]) -> str:
    data = payload.get("data")
    if not isinstance(data, dict):
        return "NEXUS status information is unavailable."
    live = data.get("live_execution_enabled")
    live_text = "disabled" if live is False else "enabled" if live is True else "unknown"
    stream = data.get("binance_stream")
    stream_text = "connected" if isinstance(stream, dict) and stream.get("connected") else "disconnected"
    capabilities = data.get("capabilities")
    capabilities = capabilities if isinstance(capabilities, dict) else {}
    return (
        "NEXUS backend status\n"
        f"Backend: {_text(data.get('backend'))}\n"
        f"Mode: {_text(data.get('trading_mode'))}\n"
        f"Live execution: {live_text}\n"
        f"Binance stream: {stream_text}\n"
        f"Discovery: {_text(capabilities.get('discovery'))}\n"
        f"Safety: {_text(capabilities.get('safety'))}\n"
        f"Performance: {_text(capabilities.get('performance'))}"
    )


def _discovery_message(payload: dict[str, Any]) -> str:
    if payload["status"] == "not_yet_run":
        return "Token discovery has not run in this backend process. This command does not trigger discovery."
    data = payload.get("data")
    if isinstance(data, list):
        return f"Backend returned {len(data)} retained discovery records."
    count = payload.get("discovered_count")
    count_text = f" The latest cycle reported {count} discovered tokens," if isinstance(count, int) else ""
    return (
        "Discovery results are not retained as token records by the backend."
        f"{count_text} but this API cannot provide their details. This command does not trigger discovery."
    )


def _safety_message(payload: dict[str, Any]) -> str:
    if payload["status"] == "not_yet_run":
        return "Token safety results have not been retained for this backend process. This command does not trigger safety checks."
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        return "No retained token safety results are available. This command does not trigger safety checks."
    lines = ["Latest retained safety inspection results (scope is limited to inspected tokens):"]
    for item in data[:8]:
        if not isinstance(item, dict):
            continue
        lines.append(
            f"{_text(item.get('token_address'), 'unknown token')}: "
            f"{_text(item.get('status'), 'UNKNOWN')}"
        )
    if len(data) > 8:
        lines.append(f"and {len(data) - 8} more inspected tokens")
    return "\n".join(lines)


def _portfolio_message(payload: dict[str, Any]) -> str:
    data = payload.get("data")
    if not isinstance(data, dict):
        return "Portfolio information is unavailable."
    lines = [
        "Private NEXUS portfolio (read-only)",
        f"Mode: {_text(data.get('mode'))}",
        f"Account starting balance: {_text(data.get('starting_balance_usd'), 'unavailable')} USD",
        f"Configured starting balance (.env): {_text(data.get('configured_starting_balance_usd'), 'unavailable')} USD",
        f"Paper balance: {_text(data.get('paper_balance_usd'), 'unavailable')} USD",
        f"Equity: {_text(data.get('equity_usd'), 'unavailable')} USD ({_text(data.get('equity_status'))})",
        f"Open positions: {_text(data.get('open_position_count'), 'unavailable')}",
        f"Recorded trades: {_text(data.get('trade_history_count'), 'unavailable')}",
    ]
    adj_count = data.get("baseline_adjustment_count")
    if isinstance(adj_count, int) and adj_count > 0:
        lines.append(
            f"Baseline adjustments: {adj_count} "
            f"({_text(data.get('net_baseline_adjustment_usd'), '0.0')} USD, excluded from P&L)"
        )
    positions = data.get("open_positions")
    if isinstance(positions, list) and positions:
        lines.append("Open position records:")
        for position in positions[:5]:
            if isinstance(position, dict):
                lines.append(
                    f"{_text(position.get('token_address'), 'unknown token')} · "
                    f"quantity {_text(position.get('quantity'), 'unavailable')}"
                )
    return "\n".join(lines)


def _performance_message(payload: dict[str, Any]) -> str:
    if payload["status"] == "not_yet_run":
        return "No performance audit is available; no CentralEngine cycle has been retained."
    data = payload.get("data")
    if not isinstance(data, dict):
        return "Performance audit is unavailable from the backend."
    summary = data.get("summary")
    summary = summary if isinstance(summary, dict) else {}
    pnl = summary.get("realized_pnl_usd") if "realized_pnl_usd" in summary else data.get("realized_pnl_usd")
    integrity = data.get("data_integrity")
    integrity_text = (
        "passed" if isinstance(integrity, dict) and integrity.get("passed") is True
        else "failed or unavailable"
    )
    lines = [
        "Latest retained performance audit",
        f"Audit status: {_text(data.get('status'))}",
    ]
    if "starting_balance_usd" in summary:
        lines.append(f"Starting balance: {_text(summary.get('starting_balance_usd'), 'unavailable')} USD")
    if "cash_balance_usd" in summary:
        lines.append(f"Cash balance: {_text(summary.get('cash_balance_usd'), 'unavailable')} USD")
    if summary.get("total_equity_usd") is not None:
        lines.append(f"Total equity: {_text(summary.get('total_equity_usd'), 'unavailable')} USD")
    lines.extend([
        f"Realized P&L: {_text(pnl, 'unavailable')} USD",
        f"Data integrity: {integrity_text}",
        f"Cycle: {_text(payload.get('cycle_id'))}",
    ])
    return "\n".join(lines)


def _paper_cycle_message(payload: dict[str, Any]) -> str:
    if payload.get("status") == "not_yet_run":
        return "No paper-trading cycle is retained. This command does not start a cycle."
    report = payload.get("data")
    if not isinstance(report, dict):
        return "Paper-cycle information is unavailable from the backend."
    lines = [
        "Latest retained paper cycle (read-only)",
        f"Cycle: {_text(report.get('cycle_id'))}",
        f"Started: {_text(report.get('started_at'))}",
        f"Finished: {_text(report.get('finished_at'))}",
        f"Status: {_text(report.get('status'))} · Executed: {_text(report.get('executed_count'), '0')} · Blocked: {_text(report.get('blocked_count'), '0')}",
    ]
    results = report.get("results")
    if not isinstance(results, list) or not results:
        lines.append("No token decisions were retained.")
        return "\n".join(lines)
    for item in results[:6]:
        if not isinstance(item, dict):
            continue
        stages = item.get("stages")
        stages = stages if isinstance(stages, dict) else {}
        strategy = stages.get("strategy") if isinstance(stages.get("strategy"), dict) else {}
        safety = stages.get("token_safety") if isinstance(stages.get("token_safety"), dict) else {}
        risk = stages.get("risk") if isinstance(stages.get("risk"), dict) else {}
        lines.append(
            f"{_text(item.get('token_address'), 'unknown token')}: "
            f"strategy {_text(strategy.get('signal'), 'not run')} · "
            f"safety {_text(safety.get('status'), 'UNKNOWN')} · "
            f"risk {_text(risk.get('decision'), 'not run')} · "
            f"{_text(item.get('status'), 'not executed')}"
        )
    if len(results) > 6:
        lines.append(f"and {len(results) - 6} more token result(s)")
    lines.append("This command does not trigger analysis or execution.")
    return "\n".join(lines)


def _public_message(command: str, payload: dict[str, Any]) -> str:
    if payload["status"] == "unavailable":
        return BACKEND_UNAVAILABLE
    return {
        "/status": _status_message,
        "/market": _market_message,
        "/discovery": _discovery_message,
        "/safety": _safety_message,
    }[command](payload)


async def handle(
    client: httpx.AsyncClient,
    update: dict[str, Any],
    *,
    backend_client: httpx.AsyncClient | None = None,
    admin_ids: frozenset[int] | set[int] | None = None,
    token: str | None = None,
    telegram_api_base: str = TELEGRAM_API_BASE,
    backend_base_url: str | None = None,
) -> None:
    message = update.get("message")
    if not isinstance(message, dict) or message.get("chat", {}).get("type") != "private":
        return

    chat = message.get("chat", {})
    chat_id = chat.get("id")
    if not isinstance(chat_id, int):
        return
    raw = message.get("text", "")
    raw = raw.strip() if isinstance(raw, str) else ""
    command = raw.split()[0].split("@")[0].lower() if raw else ""
    response: str

    if command == "/start":
        response = (
            "Welcome to NEXUS AI. This bot reads information from the existing NEXUS backend.\n"
            "Commands are read-only; discovery and safety commands do not start provider checks.\n"
            "Live or paper trade execution is not available through Telegram. Send /help for commands."
        )
    elif command == "/about":
        response = (
            "NEXUS AI provides read-only access to currently retained backend status, Binance market "
            "snapshots, discovery, safety, and administrator portfolio/performance views. "
            "Discovery and safety records may not be retained by the current API. "
            "Telegram does not start engine cycles or execute trades."
        )
    elif command == "/help":
        response = (
            "NEXUS AI commands\n"
            "/start · Introduction\n/about · About NEXUS\n/help · This command list\n"
            "/status · Backend status and capabilities\n/market · Cached market data\n"
            "/discovery · Retained discovery availability\n/safety · Retained safety results\n"
            "/portfolio · Administrator only\n/performance · Administrator only\n"
            "/cycle · Administrator only, latest retained paper cycle\n\n"
            "Commands are read-only. No discovery/safety run or trade execution is triggered."
        )
    elif command in ADMIN_COMMANDS:
        allowed_ids = get_admin_ids() if admin_ids is None else admin_ids
        user = message.get("from")
        user_id = user.get("id") if isinstance(user, dict) else None
        if not isinstance(user_id, int) or user_id not in allowed_ids:
            response = "This command is restricted to authorized administrators."
        else:
            if backend_client is None:
                response = BACKEND_UNAVAILABLE
            elif not await ensure_owner_session(
                backend_client, base_url=backend_base_url,
            ):
                response = "Private backend access is not configured or is unavailable."
            else:
                payload = await fetch_backend(
                    backend_client,
                    "owner/paper-cycle" if command == "/cycle" else command[1:],
                    base_url=backend_base_url,
                )
                if payload is None:
                    response = BACKEND_UNAVAILABLE
                elif command == "/portfolio":
                    response = _portfolio_message(payload)
                elif command == "/cycle":
                    response = _paper_cycle_message(payload)
                elif payload["status"] == "unavailable":
                    response = BACKEND_UNAVAILABLE
                else:
                    response = _performance_message(payload)
    elif command in PUBLIC_COMMANDS:
        if backend_client is None:
            response = BACKEND_UNAVAILABLE
        else:
            payload = await fetch_backend(
                backend_client, command[1:], base_url=backend_base_url,
            )
            response = BACKEND_UNAVAILABLE if payload is None else _public_message(command, payload)
    else:
        response = "That command is not available. Send /help to see the read-only commands."

    token = token or get_telegram_token()
    reply_text = response[:4000]
    telegram_response = await client.post(
        f"{telegram_api_base}/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": reply_text},
    )
    telegram_response.raise_for_status()
    telegram_result = telegram_response.json()
    if not isinstance(telegram_result, dict) or telegram_result.get("ok") is not True:
        raise RuntimeError("Telegram message delivery failed.")


async def main() -> None:
    token = get_telegram_token()
    api_base = nexus_api_base()
    admin_ids = get_admin_ids()
    print("NEXUS Telegram service starting...")
    timeout = httpx.Timeout(10.0, connect=3.0)
    async with (
        httpx.AsyncClient(timeout=httpx.Timeout(35.0)) as telegram_client,
        httpx.AsyncClient(timeout=timeout) as backend_client,
    ):
        offset = None
        print("Connected. Waiting for Telegram messages.")
        while True:
            try:
                params = {"timeout": 25, "allowed_updates": ["message"]}
                if offset is not None:
                    params["offset"] = offset
                response = await telegram_client.get(
                    f"{TELEGRAM_API_BASE}/bot{token}/getUpdates", params=params,
                )
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or not data.get("ok") or not isinstance(data.get("result"), list):
                    raise RuntimeError("Telegram update request failed.")
                for update in data["result"]:
                    if isinstance(update, dict) and isinstance(update.get("update_id"), int):
                        offset = update["update_id"] + 1
                    try:
                        await handle(
                            telegram_client, update,
                            backend_client=backend_client,
                            admin_ids=admin_ids,
                            token=token,
                            backend_base_url=api_base,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        # Do not print request URLs, response bodies, tokens, or user data.
                        print(f"Update failed: {type(exc).__name__}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"Connection error: {type(exc).__name__}; retrying.")
                await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nNEXUS Telegram service stopped.")
    except RuntimeError as exc:
        # Configuration errors are safe to report; secret values are never included.
        print(str(exc))
