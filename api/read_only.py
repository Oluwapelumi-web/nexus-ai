"""Read-only API views over currently available NEXUS runtime data."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query, Request

from api.owner_auth import require_owner
from config.settings import settings
from market_data.binance_client import BinanceClient
from market_data.service import MarketDataError


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")
SUPPORTED_MARKET_SYMBOLS = frozenset({"BTCUSDT", "ETHUSDT", "SOLUSDT"})
TRADE_HISTORY_LIMIT = 100
_URL_RE = re.compile(r"https?://[^\s)]+", re.IGNORECASE)
_CREDENTIAL_RE = re.compile(
    r"(?i)(api[_-]?key|token|secret|password)=([^&\s]+)"
)


def _public_text(value):
    if not isinstance(value, str):
        return value
    value = _URL_RE.sub("[provider URL redacted]", value)
    value = _CREDENTIAL_RE.sub(r"\1=[redacted]", value)
    return value[:500]


def _safe_checks(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for name, check in value.items():
        if not isinstance(check, dict):
            continue
        status = check.get("status")
        result[name] = {
            "value": check.get("value") if check.get("value") in (True, False, None) else None,
            "status": status if status in ("PASS", "FAIL", "UNKNOWN", "BLOCKED") else "UNKNOWN",
            "source": _public_text(check.get("source")),
            "reason": _public_text(check.get("reason")),
        }
    return result


def _safe_extension_evidence(value):
    if not isinstance(value, dict):
        return None
    return {
        "status": value.get("status"),
        "extensions": [
            _public_text(item) for item in value.get("extensions", [])
            if isinstance(item, str)
        ] if isinstance(value.get("extensions"), list) else None,
        "reasons": [
            _public_text(item) for item in value.get("reasons", [])
            if isinstance(item, str)
        ] if isinstance(value.get("reasons"), list) else [],
    }


def _report(request: Request):
    engine = getattr(request.app.state, "central_engine", None)
    value = getattr(engine, "last_report", None)
    return value if isinstance(value, dict) else None


def _intelligence_report(request: Request):
    engine = getattr(request.app.state, "central_engine", None)
    getter = getattr(engine, "get_intelligence_report", None)
    value = getter() if callable(getter) else None
    return value if isinstance(value, dict) else None


def _pool_inventory_summary(value):
    if not isinstance(value, dict):
        return None
    pools = value.get("pools")
    pools = pools if isinstance(pools, list) else []
    return {
        "source": value.get("source"),
        "coverage": value.get("coverage"),
        "coverage_complete": value.get("coverage_complete"),
        "token_address": value.get("token_address"),
        "pool_count": len(pools),
        "pools": [
            {
                key: pool.get(key)
                for key in (
                    "pair_address", "dex", "token_address", "token_name", "token_symbol",
                    "token_side", "quote_address", "quote_symbol", "price_usd", "base_price_usd",
                    "liquidity_usd", "volume_24h_usd", "received_at",
                    "source_observed_at", "source_timestamp_available", "source",
                    "price_change_1h_pct", "price_change_6h_pct", "price_change_24h_pct",
                    "buys_1h", "sells_1h",
                )
                if key in pool
            }
            for pool in pools if isinstance(pool, dict)
        ],
    }


def _safety_projection(result):
    """Keep safety states and provenance while omitting raw provider payloads."""
    evidence = result.get("evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    rpc = evidence.get("solana_rpc")
    rpc_fields = (
        "mint_address", "provider", "provider_endpoint", "identity_binding",
        "owner", "token_program", "slot", "response_id", "commitment",
        "supply", "decimals", "mint_authority", "freeze_authority",
    )
    rpc = {
        key: _public_text(rpc[key]) for key in rpc_fields if key in rpc
    } if isinstance(rpc, dict) else None

    rugcheck = evidence.get("rugcheck")
    rugcheck_fields = (
        "source", "provider", "mint_address", "retrieved_at", "report_timestamp",
        "reported_lp_locked_pct", "verification_status",
    )
    rugcheck = (
        {key: _public_text(rugcheck[key]) for key in rugcheck_fields if key in rugcheck}
        if isinstance(rugcheck, dict) else None
    )

    raydium = evidence.get("raydium_cpmm_pools")
    raydium = [
        {
            key: _public_text(item[key])
            for key in (
                "status", "pool_address", "program_id", "idl_version", "commitment",
                "provider", "provider_endpoint", "retrieved_at", "context_slots",
                "reason", "dex_label_hint", "lp_mint", "lp_mint_evidence",
                "identity_binding",
            ) if key in item
        }
        | ({"reason": _public_text(item.get("reason"))} if isinstance(item.get("reason"), str) else {})
        for item in raydium if isinstance(item, dict)
    ] if isinstance(raydium, list) else []

    return {
        key: result.get(key)
        for key in (
            "token_address", "checked_at", "status", "execution_safety_verified",
            "mint_authority_revoked", "freeze_authority_revoked",
            "lp_locked_or_burned", "honeypot_check_passed", "checks",
        )
        if key in result
    } | {
        "checks": _safe_checks(result.get("checks")),
        "evidence": {
            "solana_rpc": rpc,
            "rugcheck": rugcheck,
            "token2022_extensions": _safe_extension_evidence(evidence.get("token2022_extensions")),
            "pool_inventory": _pool_inventory_summary(evidence.get("pool_inventory")),
            "raydium_cpmm_pools": raydium,
        }
    }


def _safety_from_report(report):
    results = report.get("results")
    if not isinstance(results, list):
        return []
    output = []
    for item in results:
        if not isinstance(item, dict):
            continue
        stages = item.get("stages")
        safety = stages.get("token_safety") if isinstance(stages, dict) else None
        entry = {
            "token_address": item.get("token_address"),
            "cycle_status": item.get("status"),
            "blocked_at": item.get("blocked_at"),
            "reason": _public_text(item.get("reason")),
        }
        if isinstance(safety, dict):
            inspection = _safety_projection(safety)
            status = safety.get("status")
            if status not in ("PASS", "FAIL", "UNKNOWN", "BLOCKED"):
                status = "UNKNOWN"
                inspection["status"] = "UNKNOWN"
            entry["inspection"] = inspection
            entry["status"] = status
        elif item.get("blocked_at") == "token_safety":
            entry["status"] = "BLOCKED"
        else:
            continue
        output.append(entry)
    return output


def _trade_projection(trade):
    fields = (
        "order_id", "position_id", "token_address", "side", "status", "mode",
        "cycle_id", "originating_cycle_id",
        "fill_price_usd", "quantity", "quantity_base_units", "notional_usd",
        "gross_proceeds_usd", "trading_fee_usd", "network_fee_usd",
        "total_cost_usd", "net_proceeds_usd", "realized_pnl_usd",
        "slippage_pct", "filled_at",
    )
    return {key: trade[key] for key in fields if key in trade}


def _position_projection(position):
    fields = (
        "position_id", "token_address", "status", "quantity", "quantity_base_units",
        "token_decimals", "entry_price_usd", "total_entry_cost_usd", "opened_at",
        "exit_plan", "strategy_id", "cycle_id", "closed_by_cycle_id",
    )
    return {key: position[key] for key in fields if key in position}


def _unavailable(detail, *, status_code=503):
    raise HTTPException(status_code=status_code, detail={
        "status": "unavailable", "data": None, "reason": detail,
    })


@router.get("/status")
def get_status(request: Request):
    state = request.app.state
    stream = getattr(state, "binance_stream", None)
    hub = getattr(state, "market_hub", None)
    manager = getattr(state, "portfolio_manager", None)
    engine = getattr(state, "central_engine", None)
    executor = getattr(state, "paper_executor", None)
    intelligence_report = _intelligence_report(request)
    paper_report = _report(request)
    latest = getattr(hub, "latest", {}) if hub is not None else {}
    market_has_data = bool(latest)

    live_enabled = None
    if executor is not None and callable(getattr(executor, "get_portfolio", None)):
        try:
            configured = executor.get_portfolio().get("live_execution_enabled")
            live_enabled = configured if isinstance(configured, bool) else None
        except Exception:
            live_enabled = None

    safety_results = _safety_from_report(intelligence_report) if intelligence_report is not None else []
    discovery_capability = "not_yet_run"
    if intelligence_report is not None:
        activities = intelligence_report.get("agent_activity")
        activities = activities if isinstance(activities, dict) else {}
        discovery_activity = activities.get("token_discovery")
        discovery_activity = discovery_activity if isinstance(discovery_activity, dict) else {}
        if intelligence_report.get("status") == "ERROR" and discovery_activity.get("state") in {"ERROR", "NOT_CONFIGURED"}:
            discovery_capability = "unavailable"
        elif isinstance(intelligence_report.get("results"), list):
            discovery_capability = "available"
        else:
            discovery_capability = "unavailable_not_retained"

    return {
        "status": "available",
        "data": {
            "backend": "available",
            "trading_mode": settings.trading_mode,
            "live_execution_enabled": live_enabled,
            "services": {
                "central_engine": "configured" if engine is not None else "unavailable",
                "portfolio_manager": "available" if manager is not None else "unavailable",
                "market_stream": "configured" if stream is not None else "unavailable",
                "token_discovery": "configured" if getattr(engine, "discovery", None) is not None else "unavailable",
                "market_analyst": "configured" if getattr(engine, "analyst", None) is not None else "unavailable",
                "token_safety_inspector": "configured" if getattr(engine, "safety_inspector", None) is not None else "unavailable",
                "performance_auditor": "configured" if getattr(engine, "auditor", None) is not None else "unavailable",
            },
            "capabilities": {
                "market_data": "available" if market_has_data else (
                    "not_yet_received" if stream is not None else "unavailable"
                ),
                "portfolio": "available" if manager is not None else "unavailable",
                "discovery": discovery_capability,
                "safety": "not_yet_run" if intelligence_report is None else (
                    "available" if safety_results else "no_safety_results"
                ),
                "performance": "not_yet_run" if paper_report is None else (
                    "available" if isinstance(paper_report.get("audit"), dict) else "unavailable"
                ),
            },
            "binance_stream": {
                "connected": bool(getattr(stream, "is_connected", False)) if stream is not None else False,
                "has_received_data": market_has_data,
            },
        },
    }


@router.get("/market")
def get_market(request: Request):
    stream = getattr(request.app.state, "binance_stream", None)
    hub = getattr(request.app.state, "market_hub", None)
    if stream is None or hub is None or not isinstance(getattr(hub, "latest", None), dict):
        _unavailable("Binance stream hub is not configured.")

    tickers = []
    candles = []
    for event in hub.latest.values():
        if not isinstance(event, dict):
            continue
        try:
            timestamp = datetime.fromtimestamp(event["event_time"] / 1000, timezone.utc).isoformat()
        except (KeyError, TypeError, ValueError, OverflowError):
            timestamp = None
        item = dict(event)
        item["timestamp"] = timestamp
        if event.get("type") == "ticker":
            tickers.append(item)
        elif event.get("type") == "kline":
            candles.append(item)

    connected = bool(getattr(stream, "is_connected", False))
    has_data = bool(tickers or candles)
    if not connected and not has_data:
        _unavailable("Binance stream is disconnected and no market events are cached.")
    return {
        "status": "available" if connected and has_data else (
            "degraded" if has_data else "not_yet_received"
        ),
        "source": "Binance WebSocket market stream",
        "data": {
            "supported_symbols": list(getattr(stream, "symbols", ())),
            "stream_intervals": list(getattr(stream, "intervals", ())),
            "tickers": tickers,
            "latest_candles": candles,
            "candle_history_available": False,
            "stream_connected": connected,
        },
    }


@router.get("/candles")
async def get_candles(
    request: Request,
    symbol: str = Query("BTCUSDT", min_length=1, max_length=12),
    interval: str = Query("1m", min_length=2, max_length=3),
    limit: int = Query(300, ge=1, le=1000),
):
    """Fetch validated public Binance candles for the dashboard chart."""
    symbol = symbol.upper()
    if symbol not in SUPPORTED_MARKET_SYMBOLS:
        raise HTTPException(status_code=422, detail="Unsupported market symbol.")
    if interval not in BinanceClient.ALLOWED_INTERVALS:
        raise HTTPException(status_code=422, detail="Unsupported candle interval.")
    service = getattr(request.app.state, "market_data_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Candle history is unavailable.")
    try:
        candles = await service.get_klines(symbol=symbol, interval=interval, limit=limit)
    except (MarketDataError, ValueError):
        raise HTTPException(status_code=503, detail="Candle history is temporarily unavailable.")
    return {
        "status": "available" if candles else "empty",
        "source": "Binance REST klines",
        "data": candles,
        "symbol": symbol,
        "interval": interval,
        "count": len(candles),
        "limit": limit,
    }


@router.get("/agents")
def get_agent_activity(request: Request):
    engine = getattr(request.app.state, "central_engine", None)
    getter = getattr(engine, "get_agent_activity", None)
    if not callable(getter):
        return {"status": "unavailable", "data": None, "reason": "Agent activity is not configured."}
    activity = getter()
    public = [
        {
            "agent": item.get("agent"),
            "state": item.get("state", "NOT_CONFIGURED"),
            "last_execution_at": item.get("last_execution_at"),
            "cycle_id": item.get("cycle_id"),
            "result": item.get("result"),
        }
        for item in activity.values() if isinstance(item, dict)
    ]
    return {"status": "available", "data": public}


@router.get("/intelligence-cycle")
def get_intelligence_progress(request: Request):
    engine = getattr(request.app.state, "central_engine", None)
    getter = getattr(engine, "get_intelligence_progress", None)
    if not callable(getter):
        return {"status": "unavailable", "data": None, "reason": "Intelligence cycle is not configured."}
    progress = getter()
    public = {
        key: progress.get(key) for key in (
            "status", "cycle_id", "stage", "started_at", "finished_at",
            "processed_count", "total_candidates",
        )
    }
    return {"status": "available", "data": public}


@router.get("/portfolio")
def get_portfolio(request: Request):
    require_owner(request)
    manager = getattr(request.app.state, "portfolio_manager", None)
    executor = getattr(manager, "executor", None) if manager is not None else None
    if executor is None or not callable(getattr(executor, "get_portfolio", None)):
        _unavailable("Paper portfolio service is not configured.")
    try:
        portfolio = executor.get_portfolio()
        history = executor.get_trade_history()
        if not isinstance(portfolio, dict) or not isinstance(history, list):
            _unavailable("Paper portfolio service returned malformed data.")
    except HTTPException:
        raise
    except Exception:
        logger.exception("Portfolio API read failed")
        _unavailable("Paper portfolio data could not be read.")

    positions = portfolio.get("open_positions")
    positions = positions if isinstance(positions, list) else []
    cash = portfolio.get("cash_balance_usd")
    has_no_positions = not positions
    return {
        "status": "available",
        "source": "PortfolioManager paper executor; SQLite-backed account state",
        "data": {
            "mode": portfolio.get("mode"),
            "live_execution_enabled": portfolio.get("live_execution_enabled"),
            "configured_starting_balance_usd": settings.paper_starting_balance,
            "starting_balance_usd": portfolio.get("starting_balance_usd"),
            "paper_balance_usd": cash,
            "equity_usd": cash if has_no_positions else None,
            "equity_status": "available" if has_no_positions else "unavailable_without_fresh_position_quotes",
            "baseline_adjustment_count": portfolio.get("baseline_adjustment_count", 0),
            "net_baseline_adjustment_usd": portfolio.get("net_baseline_adjustment_usd", 0.0),
            "baseline_adjustments": [
                {
                    key: item[key]
                    for key in (
                        "adjustment_id", "adjustment_type",
                        "previous_starting_balance_usd", "new_starting_balance_usd",
                        "delta_usd", "previous_cash_balance_usd", "new_cash_balance_usd",
                        "recorded_at", "reason", "treated_as_trading_pnl", "treated_as_deposit",
                    )
                    if key in item
                }
                for item in (portfolio.get("baseline_adjustments") or [])
                if isinstance(item, dict)
            ],
            "open_positions": [_position_projection(p) for p in positions if isinstance(p, dict)],
            "trade_history": [_trade_projection(t) for t in history[-TRADE_HISTORY_LIMIT:] if isinstance(t, dict)],
            "trade_history_count": len(history),
            "trade_history_truncated": len(history) > TRADE_HISTORY_LIMIT,
            "open_position_count": len(positions),
        },
    }


@router.get("/performance")
def get_performance(request: Request):
    require_owner(request)
    report = _report(request)
    if report is None:
        return {
            "status": "not_yet_run", "source": "CentralEngine PerformanceAuditor",
            "data": None, "reason": "No CentralEngine cycle audit is available in this process.",
        }
    audit = report.get("audit")
    if not isinstance(audit, dict):
        return {
            "status": "unavailable", "source": "CentralEngine PerformanceAuditor",
            "data": None, "reason": "The latest cycle did not retain a performance audit.",
        }
    return {
        "status": "available", "source": "CentralEngine PerformanceAuditor",
        "data": audit,
        "cycle_id": report.get("cycle_id"),
        "generated_at": report.get("finished_at"),
    }


@router.get("/discovery")
def get_discovery(request: Request):
    report = _intelligence_report(request)
    if report is None:
        return {
            "status": "not_yet_run", "data": None,
            "reason": "Token discovery has not run in this process; refresh does not trigger provider requests.",
        }
    activities = report.get("agent_activity")
    activities = activities if isinstance(activities, dict) else {}
    discovery_activity = activities.get("token_discovery", {})
    discovery_activity = discovery_activity if isinstance(discovery_activity, dict) else {}
    if report.get("status") == "ERROR" and discovery_activity.get("state") in {"ERROR", "NOT_CONFIGURED"}:
        return {
            "status": "unavailable", "data": None,
            "reason": "DexScreener discovery failed; see public cycle status for the provider failure state.",
            "cycle_id": report.get("cycle_id"),
        }
    records = []
    for item in report.get("results", []):
        if not isinstance(item, dict):
            continue
        discovered = item.get("discovery_record")
        if not isinstance(discovered, dict):
            continue
        inventory = discovered.get("pool_inventory")
        stages = item.get("stages") if isinstance(item.get("stages"), dict) else {}
        market_stage = stages.get("market_analysis")
        strategy = stages.get("strategy")
        safety = stages.get("token_safety")
        risk = stages.get("risk")
        record = {
            "token_address": item.get("token_address"),
            "status": item.get("status"),
            "provider": "DexScreener",
            "received_at": max((
                pool.get("received_at") for pool in (inventory or {}).get("pools", [])
                if isinstance(pool, dict) and isinstance(pool.get("received_at"), str)
            ), default=None),
            "pool_inventory": _pool_inventory_summary(inventory),
            "market_analysis": market_stage if isinstance(market_stage, dict) else None,
            "strategy": {
                key: strategy.get(key)
                for key in ("strategy_id", "signal", "score", "reason", "exit_plan")
                if key in strategy
            } if isinstance(strategy, dict) else None,
            "risk_decision": {
                key: risk.get(key)
                for key in ("decision", "approved", "reasons", "execution_authorized")
                if key in risk
            } if isinstance(risk, dict) else None,
        }
        if isinstance(safety, dict):
            record["safety_assessment"] = _safety_projection(safety)
        records.append(record)
    return {
        "status": "available", "data": records,
        "source": "DexScreener-indexed Solana pools",
        "discovered_count": report.get("discovered_count", 0),
        "cycle_id": report.get("cycle_id"),
        "coverage": "dexscreener_indexed_pools_only",
        "coverage_complete": False,
        "discovery_scope": report.get("discovery_scope"),
    }


@router.get("/safety")
def get_safety(request: Request):
    report = _intelligence_report(request)
    if report is None:
        return {
            "status": "not_yet_run", "data": None,
            "reason": "TokenSafetyInspector has not run in this process; refresh does not trigger provider requests.",
        }
    results = _safety_from_report(report)
    return {
        "status": "available" if results else "not_yet_run",
        "source": "CentralEngine TokenSafetyInspector results",
        "scope": "Tokens on which TokenSafetyInspector ran during the latest CentralEngine cycle; other discoveries are not implied safe.",
        "data": results or None,
        "cycle_id": report.get("cycle_id"),
        "checked_at": report.get("finished_at"),
        "reason": None if results else "The latest cycle has no retained safety results.",
    }
