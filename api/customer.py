"""Customer-owned, paper-only account routes."""

from __future__ import annotations

import json
import re
import time
import uuid

from fastapi import APIRouter, HTTPException, Request, Response

from api.customer_accounts import CustomerAccountError, CustomerAccountStore, CustomerPortfolioRegistry, verify_customer_action
from api.owner_auth import cookie_samesite, cookie_secure, verify_same_origin
from api.cycle_reports import project_cycle_report
from agents.central_engine import CentralEngine
from agents.performance_auditor import PerformanceAuditor
from agents.risk_command import RiskCommand
from config.settings import settings


router = APIRouter(prefix="/api/customer")
CUSTOMER_SESSION_COOKIE = "nexus_customer_session"
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _store(request: Request) -> CustomerAccountStore:
    store = getattr(request.app.state, "customer_accounts", None)
    if not isinstance(store, CustomerAccountStore):
        raise HTTPException(status_code=503, detail="Customer accounts are unavailable.")
    return store


def _registry(request: Request) -> CustomerPortfolioRegistry:
    registry = getattr(request.app.state, "customer_portfolios", None)
    if not isinstance(registry, CustomerPortfolioRegistry):
        raise HTTPException(status_code=503, detail="Customer paper portfolios are unavailable.")
    return registry


def _body(request: Request, raw: bytes) -> dict:
    if len(raw) > 8192:
        raise HTTPException(status_code=413, detail="Customer request is too large.")
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        payload = None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="A JSON object is required.")
    return payload


def _session(request: Request) -> dict:
    session = _store(request).get_session(request.cookies.get(CUSTOMER_SESSION_COOKIE))
    if session is None:
        raise HTTPException(status_code=401, detail="Customer authentication required.")
    return session


def _set_session_cookie(response: Response, session_id: str):
    response.set_cookie(
        key=CUSTOMER_SESSION_COOKIE, value=session_id,
        max_age=CustomerAccountStore.SESSION_TTL_SECONDS,
        httponly=True, secure=cookie_secure(), samesite=cookie_samesite(), path="/",
    )
    response.headers["Cache-Control"] = "no-store"


@router.get("/session")
def get_customer_session(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    session_id = request.cookies.get(CUSTOMER_SESSION_COOKIE)
    session = _store(request).get_session(session_id)
    if session is None:
        return {"authenticated": False, "csrf_token": None, "expires_at": None}
    # Return a CSRF token only for the authenticated session; it is not an auth secret.
    return {
        "authenticated": True, "customer_id": session["customer_id"],
        "email": session["email"], "csrf_token": _store(request).rotate_csrf(session_id),
        "expires_at": session["expires_at"],
    }


def _create_customer_session(request: Request, response: Response, customer: dict):
    session_id, csrf_token, expires_at = _store(request).create_session(customer["customer_id"])
    _set_session_cookie(response, session_id)
    return {
        "authenticated": True, "customer_id": customer["customer_id"],
        "email": customer["email"], "csrf_token": csrf_token,
        "expires_at": expires_at,
    }


@router.post("/register", status_code=201)
async def register_customer(request: Request, response: Response):
    verify_same_origin(request)
    payload = _body(request, await request.body())
    email = payload.get("email")
    if not isinstance(email, str) or not EMAIL_PATTERN.fullmatch(email.strip()):
        raise HTTPException(status_code=400, detail="A valid email address is required.")
    balance = payload.get("starting_balance_usd", settings.paper_starting_balance)
    try:
        customer = _store(request).register(email, payload.get("password"), balance)
        return _create_customer_session(request, response, customer)
    except CustomerAccountError as exc:
        status = 409 if "already exists" in str(exc) else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc


@router.post("/login")
async def login_customer(request: Request, response: Response):
    verify_same_origin(request)
    payload = _body(request, await request.body())
    store = _store(request)
    source = request.client.host if request.client else "unknown"
    if not store.allow_login_attempt(source, now=time.time()):
        raise HTTPException(status_code=429, detail="Customer login is temporarily rate limited.")
    customer = store.authenticate(payload.get("email"), payload.get("password"))
    if customer is None:
        raise HTTPException(status_code=401, detail="Invalid customer credentials.")
    store.clear_login_attempts(source)
    return _create_customer_session(request, response, customer)


@router.post("/logout", status_code=204)
def logout_customer(request: Request, response: Response):
    session = _session(request)
    verify_customer_action(request, session)
    _store(request).delete_session(request.cookies.get(CUSTOMER_SESSION_COOKIE))
    response.delete_cookie(
        key=CUSTOMER_SESSION_COOKIE, path="/", httponly=True,
        secure=cookie_secure(), samesite=cookie_samesite(),
    )
    response.headers["Cache-Control"] = "no-store"
    response.status_code = 204
    return response


@router.get("/portfolio")
def get_customer_portfolio(request: Request, response: Response):
    session = _session(request)
    response.headers["Cache-Control"] = "no-store"
    with _registry(request).account(session["customer_id"], session["starting_balance_usd"]) as manager:
        portfolio = manager.get_portfolio(
            market_quote_provider=getattr(
                request.app.state, "customer_portfolio_quote_provider", None,
            ),
        )
        trades = manager.executor.get_trade_history()
        realized_pnl = sum(
            trade.get("realized_pnl_usd", 0.0)
            for trade in trades
            if isinstance(trade, dict) and isinstance(trade.get("realized_pnl_usd"), (int, float))
        )
        fees_paid = sum(
            trade.get("trading_fee_usd", 0.0) + trade.get("network_fee_usd", 0.0)
            for trade in trades
            if isinstance(trade, dict)
            and isinstance(trade.get("trading_fee_usd", 0.0), (int, float))
            and isinstance(trade.get("network_fee_usd", 0.0), (int, float))
        )
        latest_cycle = manager.get_latest_cycle_report("paper_trading")
        return {
            "status": "available", "mode": "paper", "live_execution_enabled": False,
            "customer_id": session["customer_id"],
            "configured_starting_balance_usd": session["starting_balance_usd"],
            "data": {
                "starting_balance_usd": portfolio["starting_balance_usd"],
                "cash_balance_usd": portfolio["cash_balance_usd"],
                "equity_usd": portfolio["equity_usd"],
                "equity_status": "available" if portfolio["valuation_complete"] else "unavailable_without_fresh_quotes",
                "valuation_complete": portfolio["valuation_complete"],
                "daily_pnl_usd": portfolio["daily_pnl_usd"],
                "realized_pnl_usd": realized_pnl,
                "unrealized_pnl_usd": portfolio.get("unrealized_pnl_usd"),
                "fees_paid_usd": fees_paid,
                "last_successful_data_refresh_at": (
                    portfolio.get("latest_quote_retrieved_at")
                    or latest_cycle.get("last_successful_data_refresh_at")
                    if isinstance(latest_cycle, dict) else None
                ),
                "open_positions": portfolio["open_positions"],
                "trade_history": trades,
            },
        }


@router.get("/performance")
def get_customer_performance(request: Request, response: Response):
    session = _session(request)
    response.headers["Cache-Control"] = "no-store"
    with _registry(request).account(session["customer_id"], session["starting_balance_usd"]) as manager:
        try:
            report = PerformanceAuditor().audit(manager.executor)
        except Exception as exc:
            raise HTTPException(status_code=503, detail="Customer performance report is unavailable.") from exc
        return {
            "status": "available", "mode": "paper", "live_execution_enabled": False,
            "customer_id": session["customer_id"], "data": report,
        }


@router.get("/discovery")
def get_customer_discovery(request: Request, response: Response):
    session = _session(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        with _registry(request).account(session["customer_id"], session["starting_balance_usd"]) as manager:
            report = manager.get_latest_cycle_report("intelligence_only")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Customer discovery report is unavailable.") from exc
    return {
        "status": "available" if isinstance(report, dict) else "not_yet_run",
        "mode": "intelligence_only", "trading_executed": False,
        "customer_id": session["customer_id"],
        "data": project_cycle_report(report) if isinstance(report, dict) else None,
    }


@router.post("/intelligence-cycle")
def run_customer_intelligence_cycle(request: Request, response: Response):
    """Run discovery, market analysis and safety only on the customer's ledger."""
    session = _session(request)
    verify_customer_action(request, session)
    shared_engine = getattr(request.app.state, "central_engine", None)
    if not isinstance(shared_engine, CentralEngine):
        raise HTTPException(status_code=503, detail="Customer intelligence is unavailable.")
    idempotency_key = request.headers.get("idempotency-key")
    if not isinstance(idempotency_key, str) or not 16 <= len(idempotency_key) <= 128:
        raise HTTPException(status_code=400, detail="A discovery idempotency key is required.")
    response.headers["Cache-Control"] = "no-store"
    replayed = False
    try:
        with _registry(request).account(session["customer_id"], session["starting_balance_usd"]) as manager:
            existing_cycle_id = manager.get_cycle_id_for_idempotency_key(idempotency_key)
            if existing_cycle_id is not None:
                report = manager.get_cycle_report(existing_cycle_id)
                if not isinstance(report, dict) or report.get("cycle_type") != "intelligence_only":
                    raise HTTPException(status_code=409, detail="Idempotency key was already used for another request.")
                replayed = True
            else:
                cycle_id = str(uuid.uuid4())
                manager.reserve_cycle_idempotency_key(idempotency_key, cycle_id)
                engine = CentralEngine(
                    discovery=shared_engine.discovery,
                    analyst=shared_engine.analyst,
                    strategy=shared_engine.strategy,
                    safety_inspector=shared_engine.safety_inspector,
                    risk_command=RiskCommand(config=getattr(getattr(shared_engine, "risk_command", None), "config", None)),
                    executor=manager.executor,
                    auditor=shared_engine.auditor,
                    portfolio_manager=manager,
                )
                report = engine.run_intelligence_cycle(cycle_id=cycle_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Customer intelligence cycle could not be completed.") from exc
    return {
        "status": report.get("status", "UNKNOWN"),
        "mode": "intelligence_only", "trading_executed": False,
        "live_execution_enabled": False,
        "customer_id": session["customer_id"],
        "idempotent_replay": replayed,
        "data": project_cycle_report(report),
    }


@router.post("/paper-cycle")
def run_customer_paper_cycle(request: Request, response: Response):
    """Run one explicitly requested cycle against only the authenticated account."""
    return _run_customer_paper_cycle(request, response)


@router.post("/paper-order")
async def run_customer_paper_order(request: Request, response: Response):
    """Request a selected-token order through discovery, safety, RiskCommand and paper execution."""
    session = _session(request)
    verify_customer_action(request, session)
    payload = _body(request, await request.body())
    token_address = payload.get("token_address")
    if not isinstance(token_address, str) or not 32 <= len(token_address) <= 44 or not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]+", token_address):
        raise HTTPException(status_code=400, detail="A valid Solana token address is required.")
    return _run_customer_paper_cycle(request, response, candidate_token_address=token_address)


def _run_customer_paper_cycle(request: Request, response: Response, candidate_token_address=None):
    session = _session(request)
    verify_customer_action(request, session)
    shared_engine = getattr(request.app.state, "central_engine", None)
    if not isinstance(shared_engine, CentralEngine):
        raise HTTPException(status_code=503, detail="Customer paper cycles are unavailable.")
    risk = getattr(shared_engine, "risk_command", None)
    if risk is None or not hasattr(risk, "config"):
        raise HTTPException(status_code=503, detail="Customer risk controls are unavailable.")
    idempotency_key = request.headers.get("idempotency-key")
    if not isinstance(idempotency_key, str) or not 16 <= len(idempotency_key) <= 128:
        raise HTTPException(status_code=400, detail="A cycle idempotency key is required.")

    response.headers["Cache-Control"] = "no-store"
    replayed = False
    try:
        # The registry lock spans discovery, analysis, risk, execution and report
        # persistence. Each runtime receives this customer's ledger and executor.
        with _registry(request).account(
            session["customer_id"], session["starting_balance_usd"],
        ) as manager:
            existing_cycle_id = manager.get_cycle_id_for_idempotency_key(idempotency_key)
            if existing_cycle_id is not None:
                report = manager.get_cycle_report(existing_cycle_id)
                if not isinstance(report, dict):
                    raise HTTPException(
                        status_code=409,
                        detail="A cycle with this idempotency key is already reserved and has no completed report.",
                    )
                if report.get("requested_token_address") != candidate_token_address:
                    raise HTTPException(status_code=409, detail="Idempotency key was already used for a different request.")
                replayed = True
            else:
                cycle_id = str(uuid.uuid4())
                manager.reserve_cycle_idempotency_key(idempotency_key, cycle_id)
                engine = CentralEngine(
                    discovery=shared_engine.discovery,
                    analyst=shared_engine.analyst,
                    strategy=shared_engine.strategy,
                    safety_inspector=shared_engine.safety_inspector,
                    risk_command=RiskCommand(config=getattr(risk, "config", None)),
                    executor=manager.executor,
                    auditor=shared_engine.auditor,
                    portfolio_manager=manager,
                )
                report = engine.run_cycle(
                    execute_paper=True, cycle_id=cycle_id,
                    candidate_token_address=candidate_token_address,
                    market_snapshot_provider=getattr(
                        request.app.state, "customer_market_snapshot_provider", None,
                    ),
                    execution_quote_provider=getattr(
                        request.app.state, "customer_execution_quote_provider", None,
                    ),
                    portfolio_quote_provider=getattr(
                        request.app.state, "customer_portfolio_quote_provider", None,
                    ),
                )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="Customer paper cycle could not be completed.",
        ) from exc
    return {
        "status": report.get("status", "UNKNOWN"),
        "mode": "paper", "live_execution_enabled": False,
        "customer_id": session["customer_id"],
        "idempotent_replay": replayed,
        "data": project_cycle_report(report),
    }


@router.get("/paper-cycle")
def get_customer_paper_cycle(request: Request, response: Response):
    session = _session(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        with _registry(request).account(
            session["customer_id"], session["starting_balance_usd"],
        ) as manager:
            report = manager.get_latest_cycle_report("paper_trading")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Customer paper cycle is unavailable.") from exc
    return {
        "status": "available" if isinstance(report, dict) else "not_yet_run",
        "mode": "paper", "live_execution_enabled": False,
        "customer_id": session["customer_id"],
        "data": project_cycle_report(report) if isinstance(report, dict) else None,
    }


@router.post("/portfolio/starting-balance")
async def set_customer_starting_balance(request: Request, response: Response):
    session = _session(request)
    verify_customer_action(request, session)
    payload = _body(request, await request.body())
    amount = payload.get("starting_balance_usd")
    registry = _registry(request)
    try:
        with registry.account(session["customer_id"], session["starting_balance_usd"]) as manager:
            adjustment = manager.adjust_configured_starting_balance(amount)
            _store(request).update_starting_balance(session["customer_id"], amount)
    except CustomerAccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Paper account baseline could not be updated.") from exc
    response.headers["Cache-Control"] = "no-store"
    return {
        "status": "unchanged" if adjustment is None else "adjusted",
        "configured_starting_balance_usd": float(amount),
        "adjustment": adjustment,
        "mode": "paper", "live_execution_enabled": False,
    }
