"""Owner authentication and explicitly requested intelligence actions."""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from api.owner_auth import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    OWNER_DEVICE_TTL_SECONDS,
    OwnerDeviceError,
    OwnerDeviceStore,
    cookie_secure,
    cookie_samesite,
    require_owner,
    require_owner_action,
    verify_same_origin,
)
from api.read_only import get_performance, get_portfolio
from api.cycle_reports import cycle_history_summary, project_cycle_report
from config.settings import settings


auth_router = APIRouter(prefix="/api/auth")
owner_router = APIRouter(prefix="/api/owner")


def _paper_progress_lock(app_state) -> threading.Lock:
    lock = getattr(app_state, "paper_cycle_progress_lock", None)
    if not isinstance(lock, type(threading.Lock())):
        lock = threading.Lock()
        app_state.paper_cycle_progress_lock = lock
    return lock


def _read_paper_progress(app_state) -> dict:
    with _paper_progress_lock(app_state):
        progress = getattr(app_state, "paper_cycle_progress", None)
        if isinstance(progress, dict):
            return dict(progress)
        return {"status": "NOT_YET_RUN", "cycle_id": None}


def _set_paper_progress(app_state, value: dict) -> None:
    with _paper_progress_lock(app_state):
        app_state.paper_cycle_progress = dict(value)


def _update_paper_progress(app_state, updates: dict) -> None:
    with _paper_progress_lock(app_state):
        progress = getattr(app_state, "paper_cycle_progress", None)
        if not isinstance(progress, dict):
            progress = {"status": "NOT_YET_RUN", "cycle_id": None}
            app_state.paper_cycle_progress = progress
        progress.update(updates)


def _device_store(request: Request) -> OwnerDeviceStore:
    store = getattr(request.app.state, "owner_device_store", None)
    if not isinstance(store, OwnerDeviceStore):
        raise HTTPException(status_code=503, detail="Owner device service is unavailable.")
    return store


def _set_owner_device_cookies(response: Response, credential: str, csrf_token: str):
    response.set_cookie(
        key=SESSION_COOKIE_NAME, value=credential,
        max_age=OWNER_DEVICE_TTL_SECONDS, httponly=True, secure=cookie_secure(),
        samesite=cookie_samesite(), path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME, value=csrf_token,
        max_age=OWNER_DEVICE_TTL_SECONDS, httponly=False, secure=cookie_secure(),
        samesite=cookie_samesite(), path="/",
    )
    response.headers["Cache-Control"] = "no-store"


@auth_router.get("/session")
def get_session(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    store = _device_store(request)
    credential = request.cookies.get(SESSION_COOKIE_NAME)
    session = store.get(credential)
    if session is None:
        response.delete_cookie(
            key=CSRF_COOKIE_NAME, path="/", httponly=False,
            secure=cookie_secure(), samesite=cookie_samesite(),
        )
        return {"authenticated": False, "csrf_token": None, "expires_at": None}
    csrf_token = request.cookies.get(CSRF_COOKIE_NAME)
    if not store.csrf_is_valid(credential, csrf_token):
        csrf_token = store.rotate_csrf(credential)
    if csrf_token is None:
        return {"authenticated": False, "csrf_token": None, "expires_at": None}
    response.set_cookie(
        key=CSRF_COOKIE_NAME, value=csrf_token,
        max_age=OWNER_DEVICE_TTL_SECONDS, httponly=False, secure=cookie_secure(),
        samesite=cookie_samesite(), path="/",
    )
    return {
        "authenticated": True,
        "csrf_token": csrf_token,
        "expires_at": session.expires_at,
    }


@auth_router.post("/enroll")
async def enroll_owner_device(request: Request, response: Response):
    verify_same_origin(request)
    body = await request.body()
    if len(body) > 8192:
        raise HTTPException(status_code=413, detail="Owner enrollment request is too large.")
    try:
        payload = json.loads(body)
    except (ValueError, TypeError):
        payload = None
    code = payload.get("code") if isinstance(payload, dict) else None
    try:
        credential, csrf_token, expires_at = _device_store(request).enroll(code)
    except OwnerDeviceError as exc:
        status = 409 if "already registered" in str(exc) else 401
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    _set_owner_device_cookies(response, credential, csrf_token)
    return {"authenticated": True, "csrf_token": csrf_token, "expires_at": expires_at}


@auth_router.post("/login")
def disabled_password_login(request: Request):
    verify_same_origin(request)
    raise HTTPException(
        status_code=410,
        detail="Owner password login is disabled. Register this device with a one-time pairing code.",
    )


@auth_router.post("/logout", status_code=204)
def logout(request: Request, response: Response):
    require_owner_action(request)
    _device_store(request).revoke(request.cookies.get(SESSION_COOKIE_NAME))
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=cookie_secure(),
        samesite=cookie_samesite(),
    )
    response.delete_cookie(
        key=CSRF_COOKIE_NAME, path="/", httponly=False,
        secure=cookie_secure(), samesite=cookie_samesite(),
    )
    response.headers["Cache-Control"] = "no-store"
    response.status_code = 204
    return response


@owner_router.get("/agents")
def get_owner_agents(request: Request):
    require_owner(request)
    engine = getattr(request.app.state, "central_engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail="Central engine is unavailable.")
    return {"status": "available", "data": engine.get_agent_activity()}


@owner_router.get("/intelligence-cycle")
def get_owner_intelligence_cycle(request: Request, response: Response = None):
    require_owner(request)
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    engine = getattr(request.app.state, "central_engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail="Central engine is unavailable.")
    report = engine.get_intelligence_report()
    if not isinstance(report, dict):
        manager = getattr(request.app.state, "portfolio_manager", None)
        getter = getattr(manager, "get_latest_cycle_report", None)
        if callable(getter):
            report = getter("intelligence_only")
    return {
        "status": "available",
        "progress": engine.get_intelligence_progress(),
        "data": project_cycle_report(report) if isinstance(report, dict) else None,
    }


@owner_router.get("/paper-cycle")
def get_owner_paper_cycle(request: Request, response: Response = None):
    require_owner(request)
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    engine = getattr(request.app.state, "central_engine", None)
    manager = getattr(request.app.state, "portfolio_manager", None)
    if engine is None and not callable(getattr(manager, "get_latest_cycle_report", None)):
        raise HTTPException(status_code=503, detail="Central engine is unavailable.")
    report = getattr(engine, "last_report", None)
    if not isinstance(report, dict):
        getter = getattr(manager, "get_latest_cycle_report", None)
        if callable(getter):
            report = getter("paper_trading")
    progress = _read_paper_progress(request.app.state)
    if not isinstance(report, dict):
        return {
            "status": "not_yet_run", "data": None,
            "progress": progress,
            "reason": "No paper-trading cycle is retained.",
        }
    return {
        "status": "available", "data": project_cycle_report(report),
        "progress": progress,
    }


@owner_router.get("/cycle-history")
def get_owner_cycle_history(request: Request, response: Response = None):
    require_owner(request)
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    manager = getattr(request.app.state, "portfolio_manager", None)
    getter = getattr(manager, "get_cycle_reports", None)
    if not callable(getter):
        return {
            "status": "unavailable", "data": None,
            "reason": "Persistent cycle history is not configured.",
        }
    try:
        reports = getter(limit=100)
    except Exception:
        raise HTTPException(status_code=503, detail="Cycle history is unavailable.")
    return {
        "status": "available",
        "data": [cycle_history_summary(report) for report in reports],
        "source": "SQLite cycle report history",
        "limit": 100,
    }


@owner_router.get("/cycle-reports/{cycle_id}")
def get_owner_cycle_report(request: Request, cycle_id: str, response: Response = None):
    require_owner(request)
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    manager = getattr(request.app.state, "portfolio_manager", None)
    getter = getattr(manager, "get_cycle_report", None)
    if not callable(getter):
        raise HTTPException(status_code=503, detail="Cycle reports are unavailable.")
    try:
        report = getter(cycle_id)
    except Exception:
        raise HTTPException(status_code=503, detail="Cycle report is unavailable.")
    if not isinstance(report, dict):
        raise HTTPException(status_code=404, detail="Cycle report was not found.")
    return {"status": "available", "data": project_cycle_report(report)}


@owner_router.get("/cycle-reports/{cycle_id}/export")
def export_owner_cycle_report(request: Request, cycle_id: str):
    require_owner(request)
    manager = getattr(request.app.state, "portfolio_manager", None)
    getter = getattr(manager, "get_cycle_report", None)
    if not callable(getter):
        raise HTTPException(status_code=503, detail="Cycle reports are unavailable.")
    try:
        report = getter(cycle_id)
    except Exception:
        raise HTTPException(status_code=503, detail="Cycle report is unavailable.")
    if not isinstance(report, dict):
        raise HTTPException(status_code=404, detail="Cycle report was not found.")
    return JSONResponse(
        content=project_cycle_report(report),
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="nexus-cycle-report.json"',
        },
    )


@owner_router.post("/paper-cycle", status_code=202)
async def start_owner_paper_cycle(request: Request):
    """Explicitly request a paper-only cycle; no live execution path exists."""
    require_owner_action(request)
    engine = getattr(request.app.state, "central_engine", None)
    run_cycle = getattr(engine, "run_cycle", None)
    if not callable(run_cycle):
        raise HTTPException(status_code=503, detail="Paper cycle is unavailable.")
    lock = getattr(request.app.state, "intelligence_cycle_request_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        request.app.state.intelligence_cycle_request_lock = lock
    if lock.locked():
        raise HTTPException(status_code=409, detail="Another engine cycle is already running.")
    await lock.acquire()
    cycle_id = str(uuid.uuid4())
    _set_paper_progress(request.app.state, {
        "status": "QUEUED", "cycle_id": cycle_id,
        "started_at": None, "finished_at": None, "reason": None,
    })
    loop = asyncio.get_running_loop()
    done = asyncio.Event()

    def release_request_lock():
        lock.release()
        done.set()

    def run_paper_cycle():
        started_at = datetime.now(timezone.utc).isoformat()
        _update_paper_progress(request.app.state, {
            "status": "RUNNING", "started_at": started_at,
        })
        try:
            report = run_cycle(execute_paper=True, cycle_id=cycle_id)
            _update_paper_progress(request.app.state, {
                "status": report.get("status", "UNKNOWN") if isinstance(report, dict) else "ERROR",
                "cycle_id": report.get("cycle_id", cycle_id) if isinstance(report, dict) else cycle_id,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "reason": None,
            })
        except Exception as exc:
            _update_paper_progress(request.app.state, {
                "status": "ERROR", "finished_at": datetime.now(timezone.utc).isoformat(),
                "reason": f"Paper cycle failed ({type(exc).__name__}).",
            })
        finally:
            loop.call_soon_threadsafe(release_request_lock)

    thread = threading.Thread(
        target=run_paper_cycle, name="nexus-owner-paper-cycle", daemon=True,
    )
    request.app.state.paper_cycle_thread = thread
    request.app.state.paper_cycle_done = done
    try:
        thread.start()
    except RuntimeError as exc:
        lock.release()
        done.set()
        _update_paper_progress(request.app.state, {
            "status": "ERROR", "finished_at": datetime.now(timezone.utc).isoformat(),
            "reason": "Paper cycle could not be started.",
        })
        raise HTTPException(status_code=503, detail="Paper cycle could not be started.") from exc
    return {
        "status": "accepted", "cycle_id": cycle_id,
        "mode": "paper", "live_execution_enabled": False,
    }


@owner_router.post("/intelligence-cycle", status_code=202)
async def start_owner_intelligence_cycle(request: Request):
    require_owner_action(request)
    engine = getattr(request.app.state, "central_engine", None)
    if engine is None or not callable(getattr(engine, "run_intelligence_cycle", None)):
        raise HTTPException(status_code=503, detail="Intelligence cycle is unavailable.")

    lock = getattr(request.app.state, "intelligence_cycle_request_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        request.app.state.intelligence_cycle_request_lock = lock
    if lock.locked():
        raise HTTPException(status_code=409, detail="An intelligence cycle is already running.")
    await lock.acquire()
    cycle_id = str(uuid.uuid4())
    queue_cycle = getattr(engine, "queue_intelligence_cycle", None)
    if callable(queue_cycle):
        queue_cycle(cycle_id)

    loop = asyncio.get_running_loop()
    done = asyncio.Event()

    def release_request_lock():
        lock.release()
        done.set()

    def run_cycle():
        try:
            engine.run_intelligence_cycle(cycle_id=cycle_id)
        except Exception:
            request.app.state.owner_cycle_task_error = "Intelligence cycle failed unexpectedly."
        finally:
            loop.call_soon_threadsafe(release_request_lock)

    thread = threading.Thread(
        target=run_cycle, name="nexus-owner-intelligence-cycle", daemon=True,
    )
    request.app.state.intelligence_cycle_thread = thread
    request.app.state.intelligence_cycle_done = done
    try:
        thread.start()
    except RuntimeError as exc:
        lock.release()
        done.set()
        raise HTTPException(status_code=503, detail="Intelligence cycle could not be started.") from exc
    return {
        "status": "accepted",
        "cycle_id": cycle_id,
        "cycle": engine.get_intelligence_progress(),
    }


@owner_router.get("/portfolio")
def get_owner_portfolio(request: Request):
    require_owner(request)
    return get_portfolio(request)


@owner_router.post("/portfolio/baseline-adjustment")
def adjust_owner_portfolio_baseline(request: Request):
    """Explicitly reconcile an owner's paper account to PAPER_STARTING_BALANCE."""
    require_owner_action(request)
    manager = getattr(request.app.state, "portfolio_manager", None)
    adjust = getattr(manager, "adjust_configured_starting_balance", None)
    if not callable(adjust):
        raise HTTPException(status_code=503, detail="Paper account adjustment is unavailable.")
    try:
        adjustment = adjust(settings.paper_starting_balance)
    except Exception:
        raise HTTPException(status_code=409, detail="Paper account baseline could not be adjusted.")
    return {
        "status": "unchanged" if adjustment is None else "adjusted",
        "configured_starting_balance_usd": settings.paper_starting_balance,
        "adjustment": adjustment,
        "mode": "paper",
        "live_execution_enabled": False,
    }


@owner_router.get("/performance")
def get_owner_performance(request: Request):
    require_owner(request)
    return get_performance(request)
