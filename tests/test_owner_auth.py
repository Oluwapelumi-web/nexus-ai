import asyncio
import json
import threading
import tempfile
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException, Response
from starlette.requests import Request
import pytest

from agents.trade_executor import PaperTradeExecutor
from agents.portfolio_manager import PortfolioManager
from api.owner import (
    auth_router,
    disabled_password_login,
    enroll_owner_device,
    get_session,
    get_owner_agents,
    get_owner_cycle_history,
    get_owner_cycle_report,
    get_owner_intelligence_cycle,
    get_owner_paper_cycle,
    export_owner_cycle_report,
    logout,
    owner_router,
    start_owner_intelligence_cycle,
    start_owner_paper_cycle,
    adjust_owner_portfolio_baseline,
)
from api.owner_auth import (
    CSRF_COOKIE_NAME,
    OwnerDeviceError,
    OwnerDeviceStore,
    SESSION_COOKIE_NAME,
    _codespaces_frontend_origin,
    verify_same_origin,
)
from api.read_only import get_performance, get_portfolio, get_status, router as public_router


ORIGIN = "http://testserver"


class CycleEngine:
    def __init__(self):
        self.run_calls = 0
        self.finished = threading.Event()
        self.progress = {"status": "NOT_YET_RUN", "cycle_id": None}
        self.report = None
        self.paper_cycle_calls = []

    def get_intelligence_progress(self):
        return self.progress

    def get_intelligence_report(self):
        return self.report

    def get_agent_activity(self):
        return {"token_discovery": {"agent": "token_discovery", "state": "READY"}}

    def run_intelligence_cycle(self, cycle_id=None):
        self.run_calls += 1
        cycle_id = cycle_id or "cycle-test"
        self.progress = {"status": "COMPLETED", "cycle_id": cycle_id}
        self.report = {"status": "COMPLETED", "cycle_id": cycle_id, "results": []}
        self.finished.set()
        return self.report

    def run_cycle(self, **kwargs):
        self.paper_cycle_calls.append(kwargs)
        return {
            "cycle_id": kwargs["cycle_id"], "cycle_type": "paper_trading",
            "status": "COMPLETED", "executed_count": 0,
        }


def make_app(*, engine=None):
    app = FastAPI()
    app.include_router(public_router)
    app.include_router(auth_router)
    app.include_router(owner_router)
    auth_tempdir = tempfile.TemporaryDirectory()
    app.state._owner_auth_tempdir = auth_tempdir
    app.state.owner_device_store = OwnerDeviceStore(
        f"{auth_tempdir.name}/owner-auth.sqlite3",
    )
    executor = PaperTradeExecutor(starting_balance_usd=456.0)
    app.state.central_engine = engine or CycleEngine()
    app.state.paper_executor = executor
    app.state.portfolio_manager = SimpleNamespace(executor=executor)
    app.state.binance_stream = SimpleNamespace(is_connected=False, symbols=(), intervals=())
    app.state.market_hub = SimpleNamespace(latest={})
    return app


def request(app, path, method="GET", *, cookie=None, headers=(), body=b""):
    request_headers = [(b"host", b"testserver")]
    request_headers.extend((key.lower().encode(), value.encode()) for key, value in headers)
    if cookie:
        request_headers.append((b"cookie", cookie.encode()))
    scope = {
        "type": "http", "app": app, "method": method, "path": path,
        "headers": request_headers,
        "receive": lambda: asyncio.sleep(0, result={
            "type": "http.request", "body": body, "more_body": False,
        }),
    }
    return Request(scope, receive=scope["receive"])


def enroll_direct(app, *, headers=(("origin", ORIGIN),), code=None):
    code = code or app.state.owner_device_store.issue_enrollment_code()
    response = Response()
    result = asyncio.run(enroll_owner_device(
        request(
            app, "/api/auth/enroll", "POST", headers=headers,
            body=json.dumps({"code": code}).encode(),
        ),
        response,
    ))
    return result, response


def test_private_portfolio_and_performance_require_owner_session():
    app = make_app()
    assert get_status(request(app, "/api/status"))["status"] == "available"
    for endpoint in (get_portfolio, get_performance, get_owner_agents, get_owner_intelligence_cycle, get_owner_paper_cycle, get_owner_cycle_history):
        try:
            endpoint(request(app, "/private"))
            raise AssertionError("Unauthenticated owner request was accepted.")
        except HTTPException as exc:
            assert exc.status_code == 401


def test_registered_device_cookie_and_authenticated_private_reads():
    app = make_app()
    result, response = enroll_direct(app)
    assert result["authenticated"] is True
    assert "httponly" in response.headers["set-cookie"].lower()
    assert "samesite=lax" in response.headers["set-cookie"].lower()
    assert "secure" in response.headers["set-cookie"].lower()
    assert "path=/" in response.headers["set-cookie"].lower()
    assert "domain=" not in response.headers["set-cookie"].lower()
    assert "max-age=315360000" in response.headers["set-cookie"].lower()
    session_id = response.headers["set-cookie"].split("=", 1)[1].split(";", 1)[0]
    cookie = f"{SESSION_COOKIE_NAME}={session_id}"
    assert get_portfolio(request(app, "/api/portfolio", cookie=cookie))["data"]["paper_balance_usd"] == 456.0
    assert get_owner_agents(request(app, "/api/owner/agents", cookie=cookie))["data"]


def test_owner_actions_require_origin_and_csrf_and_logout_revokes_device():
    app = make_app()
    try:
        asyncio.run(start_owner_intelligence_cycle(request(app, "/api/owner/intelligence-cycle", "POST")))
        raise AssertionError("Cross-origin owner action was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 403
    assert app.state.central_engine.run_calls == 0

    result, response = enroll_direct(app)
    session_id = response.headers["set-cookie"].split("=", 1)[1].split(";", 1)[0]
    csrf_cookie = response.headers.getlist("set-cookie")[1].split("=", 1)[1].split(";", 1)[0]
    cookie = f"{SESSION_COOKIE_NAME}={session_id}; {CSRF_COOKIE_NAME}={csrf_cookie}"
    csrf = result["csrf_token"]
    try:
        asyncio.run(start_owner_intelligence_cycle(request(
            app, "/api/owner/intelligence-cycle", "POST", cookie=cookie,
            headers=(("origin", ORIGIN), ("x-csrf-token", "wrong")),
        )))
        raise AssertionError("Invalid CSRF token was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 403
    assert app.state.central_engine.run_calls == 0

    async def start_and_wait():
        result = await start_owner_intelligence_cycle(request(
            app, "/api/owner/intelligence-cycle", "POST", cookie=cookie,
            headers=(("origin", ORIGIN), ("x-csrf-token", csrf)),
        ))
        await app.state.intelligence_cycle_done.wait()
        return result

    accepted = asyncio.run(start_and_wait())
    assert accepted["status"] == "accepted"
    assert app.state.central_engine.run_calls == 1

    logout_response = Response()
    logged_out = logout(request(
        app, "/api/auth/logout", "POST", cookie=cookie,
        headers=(("origin", ORIGIN), ("x-csrf-token", csrf)),
    ), logout_response)
    assert logged_out.status_code == 204
    try:
        get_portfolio(request(app, "/api/portfolio", cookie=cookie))
        raise AssertionError("Logged-out session remained valid.")
    except HTTPException as exc:
        assert exc.status_code == 401


def test_owner_origin_diagnostic_logs_decision_without_credentials(caplog):
    app = make_app()
    req = request(
        app, "/api/auth/enroll", "POST",
        cookie="nexus_owner_session=DO_NOT_LOG_COOKIE",
        headers=(
            ("origin", "https://secret-user:secret-pass@attacker.example"),
            ("referer", "https://attacker.example/enroll?token=DO_NOT_LOG_QUERY"),
            ("sec-fetch-site", "cross-site"),
        ),
    )
    with pytest.raises(HTTPException) as exc:
        verify_same_origin(req)
    assert exc.value.status_code == 403
    assert "same-origin request validation rejected request" in caplog.text
    assert "cross-site" in caplog.text
    assert "attacker.example" in caplog.text
    assert "secret-user" not in caplog.text
    assert "secret-pass" not in caplog.text
    assert "DO_NOT_LOG_COOKIE" not in caplog.text
    assert "DO_NOT_LOG_QUERY" not in caplog.text


def test_paper_cycle_is_owner_csrf_protected_and_explicitly_paper_only():
    app = make_app()
    try:
        asyncio.run(start_owner_paper_cycle(request(
            app, "/api/owner/paper-cycle", "POST", headers=(("origin", ORIGIN),),
        )))
        raise AssertionError("Unauthenticated paper cycle was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 401

    result, response = enroll_direct(app)
    session_id = response.headers["set-cookie"].split("=", 1)[1].split(";", 1)[0]
    csrf_cookie = response.headers.getlist("set-cookie")[1].split("=", 1)[1].split(";", 1)[0]
    cookie = f"{SESSION_COOKIE_NAME}={session_id}; {CSRF_COOKIE_NAME}={csrf_cookie}"

    async def start_and_wait():
        accepted = await start_owner_paper_cycle(request(
            app, "/api/owner/paper-cycle", "POST", cookie=cookie,
            headers=(("origin", ORIGIN), ("x-csrf-token", result["csrf_token"])),
        ))
        await app.state.paper_cycle_done.wait()
        return accepted

    accepted = asyncio.run(start_and_wait())
    assert accepted["mode"] == "paper"
    assert accepted["live_execution_enabled"] is False
    assert app.state.central_engine.paper_cycle_calls[0]["execute_paper"] is True
    assert app.state.central_engine.paper_cycle_calls[0]["cycle_id"] == accepted["cycle_id"]


def test_baseline_adjustment_is_owner_action_and_uses_central_setting(monkeypatch, tmp_path):
    from config.settings import settings
    monkeypatch.setattr(settings, "paper_starting_balance", 1234.5)
    app = make_app()
    app.state.portfolio_manager = PortfolioManager(
        app.state.paper_executor, str(tmp_path / "owner-adjustment.sqlite3"),
    )
    try:
        adjust_owner_portfolio_baseline(request(
            app, "/api/owner/portfolio/baseline-adjustment", "POST",
            headers=(("origin", ORIGIN),),
        ))
        raise AssertionError("Unauthenticated account adjustment was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 401

    result, response = enroll_direct(app)
    session_id = response.headers["set-cookie"].split("=", 1)[1].split(";", 1)[0]
    csrf_cookie = response.headers.getlist("set-cookie")[1].split("=", 1)[1].split(";", 1)[0]
    cookie = f"{SESSION_COOKIE_NAME}={session_id}; {CSRF_COOKIE_NAME}={csrf_cookie}"
    try:
        adjust_owner_portfolio_baseline(request(
            app, "/api/owner/portfolio/baseline-adjustment", "POST", cookie=cookie,
            headers=(("origin", ORIGIN), ("x-csrf-token", "wrong")),
        ))
        raise AssertionError("CSRF-invalid account adjustment was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 403

    outcome = adjust_owner_portfolio_baseline(request(
        app, "/api/owner/portfolio/baseline-adjustment", "POST", cookie=cookie,
        headers=(("origin", ORIGIN), ("x-csrf-token", result["csrf_token"])),
    ))
    assert outcome["status"] == "adjusted"
    assert outcome["configured_starting_balance_usd"] == 1234.5
    assert outcome["live_execution_enabled"] is False


def test_cycle_report_export_is_owner_only_and_returns_sanitized_persisted_json(tmp_path, monkeypatch):
    app = make_app()
    manager = PortfolioManager(
        executor=app.state.portfolio_manager.executor,
        database_path=str(tmp_path / "reports.sqlite3"),
    )
    report = {
        "cycle_id": "persisted-1", "cycle_type": "intelligence_only",
        "started_at": "2026-12-10T00:00:00+00:00",
        "finished_at": "2026-12-10T00:00:01+00:00", "status": "ERROR",
        "results": [], "errors": [{
            "stage": "provider", "error": "Failed https://provider.test/?api_key=private",
        }],
    }
    manager.save_cycle_report(report)
    app.state.portfolio_manager = manager

    try:
        export_owner_cycle_report(
            request(app, "/api/owner/cycle-reports/persisted-1/export"), "persisted-1",
        )
        raise AssertionError("Unauthenticated cycle report export was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 401

    _, response = enroll_direct(app)
    session_id = response.headers["set-cookie"].split("=", 1)[1].split(";", 1)[0]
    result = export_owner_cycle_report(
        request(
            app, "/api/owner/cycle-reports/persisted-1/export",
            cookie=f"{SESSION_COOKIE_NAME}={session_id}",
        ),
        "persisted-1",
    )
    body = json.loads(result.body)
    assert result.headers["content-disposition"].endswith('filename="nexus-cycle-report.json"')
    assert body["cycle_id"] == "persisted-1"
    assert body["errors"][0]["error"].endswith("[provider URL redacted]")
    assert "private" not in result.body.decode()
    detail = get_owner_cycle_report(
        request(app, "/api/owner/cycle-reports/persisted-1",
                cookie=f"{SESSION_COOKIE_NAME}={session_id}"),
        "persisted-1",
    )
    assert detail["data"]["cycle_id"] == "persisted-1"
    history = get_owner_cycle_history(
        request(app, "/api/owner/cycle-history",
                cookie=f"{SESSION_COOKIE_NAME}={session_id}"),
    )
    assert history["data"][0]["cycle_id"] == "persisted-1"
    assert "results" not in history["data"][0]


def test_enrollment_code_expires_and_cannot_be_reused(tmp_path):
    now = [100.0]
    store = OwnerDeviceStore(tmp_path / "owner-auth.sqlite3", clock=lambda: now[0])
    expired_code = store.issue_enrollment_code(ttl_seconds=5)
    now[0] += 6
    try:
        store.enroll(expired_code)
        raise AssertionError("Expired enrollment code was accepted.")
    except OwnerDeviceError:
        pass

    app = make_app()
    code = app.state.owner_device_store.issue_enrollment_code()
    enroll_direct(app, code=code)
    try:
        app.state.owner_device_store.enroll(code)
        raise AssertionError("A reused enrollment code was accepted.")
    except OwnerDeviceError:
        pass


def test_owner_device_registration_survives_store_restart_and_revocation(tmp_path):
    database = tmp_path / "owner-auth.sqlite3"
    first_store = OwnerDeviceStore(database)
    code = first_store.issue_enrollment_code()
    credential, _, _ = first_store.enroll(code)

    restarted_store = OwnerDeviceStore(database)
    assert restarted_store.get(credential) is not None
    assert restarted_store.revoke(credential) is True
    assert OwnerDeviceStore(database).get(credential) is None


def test_session_endpoint_restores_registered_device_after_backend_store_restart():
    app = make_app()
    result, response = enroll_direct(app)
    set_cookies = response.headers.getlist("set-cookie")
    credential = set_cookies[0].split("=", 1)[1].split(";", 1)[0]
    csrf = set_cookies[1].split("=", 1)[1].split(";", 1)[0]
    database_path = app.state.owner_device_store.database_path
    app.state.owner_device_store = OwnerDeviceStore(database_path)

    session = get_session(request(
        app, "/api/auth/session",
        cookie=f"{SESSION_COOKIE_NAME}={credential}; {CSRF_COOKIE_NAME}={csrf}",
    ), Response())
    assert session["authenticated"] is True
    assert session["csrf_token"] == result["csrf_token"]


def test_database_stores_only_hashes_of_enrollment_code_and_device_credential(tmp_path):
    import sqlite3

    store = OwnerDeviceStore(tmp_path / "owner-auth.sqlite3")
    code = store.issue_enrollment_code()
    with sqlite3.connect(store.database_path) as connection:
        stored_code_hash = connection.execute(
            "SELECT code_hash FROM owner_enrollment"
        ).fetchone()[0]
    assert stored_code_hash == store._digest(code)
    assert stored_code_hash != code
    credential, _, _ = store.enroll(code)
    with sqlite3.connect(store.database_path) as connection:
        code_hash = connection.execute(
            "SELECT code_hash FROM owner_enrollment"
        ).fetchone()
        device_hash = connection.execute(
            "SELECT credential_hash FROM owner_devices"
        ).fetchone()[0]
    assert code_hash is None
    assert store._digest(code) not in device_hash
    assert credential not in device_hash
    assert device_hash == store._digest(credential)


def test_password_login_is_retired_and_same_origin_remains_required():
    app = make_app()
    missing_origin = request(app, "/api/auth/login", "POST")
    try:
        disabled_password_login(missing_origin)
        raise AssertionError("Password login without Origin was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 403
    try:
        disabled_password_login(request(
            app, "/api/auth/login", "POST", headers=(("origin", ORIGIN),),
        ))
        raise AssertionError("Retired password login was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 410


def test_codespaces_frontend_origin_is_accepted_even_if_inherited_allowlist_is_stale(monkeypatch):
    monkeypatch.setenv("OWNER_ALLOWED_ORIGINS", "https://old-dashboard.example")
    monkeypatch.setenv("CODESPACE_NAME", "expert-disco-example123")
    monkeypatch.setenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")

    verify_same_origin(request(
        make_app(), "/api/auth/login", "POST",
        headers=(("origin", "https://expert-disco-example123-5173.app.github.dev"),),
    ))


def test_cookie_security_is_secure_for_codespaces_but_configurable_for_local_dev(monkeypatch):
    from api.owner_auth import cookie_secure

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("OWNER_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("CODESPACE_NAME", "nexus-demo")
    monkeypatch.setenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")
    assert cookie_secure() is True

    monkeypatch.delenv("CODESPACE_NAME", raising=False)
    monkeypatch.delenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", raising=False)
    assert cookie_secure() is False
    monkeypatch.setenv("OWNER_COOKIE_SECURE", "true")
    assert cookie_secure() is True
    monkeypatch.setenv("OWNER_COOKIE_SECURE", "false")
    assert cookie_secure() is False


def test_real_enrollment_route_accepts_public_codespaces_origin_and_rejects_unrelated_origin(
    monkeypatch, tmp_path,
):
    codespace_name = "expert-disco-pjj47pwxjjjvc96gj"
    forwarding_domain = "app.github.dev"
    public_origin = f"https://{codespace_name}-5173.{forwarding_domain}"
    monkeypatch.setenv("CODESPACE_NAME", codespace_name)
    monkeypatch.setenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", forwarding_domain)
    monkeypatch.setenv("OWNER_ALLOWED_ORIGINS", "https://stale-dashboard.example")

    app = FastAPI()
    app.include_router(auth_router)
    app.state.owner_device_store = OwnerDeviceStore(tmp_path / "owner-auth.sqlite3")
    code = app.state.owner_device_store.issue_enrollment_code()

    async def reject_unrelated_origin():
        await enroll_owner_device(
            request(
                app, "/api/auth/enroll", "POST",
                headers=(("origin", "https://unrelated.example"),),
                body=json.dumps({"code": code}).encode(),
            ),
            Response(),
        )

    with pytest.raises(HTTPException) as rejected:
        asyncio.run(reject_unrelated_origin())
    assert rejected.value.status_code == 403

    result, response = enroll_direct(app, headers=(("origin", public_origin),), code=code)
    assert result["authenticated"] is True
    cookies = response.headers.getlist("set-cookie")
    assert any("nexus_owner_session=" in value and "httponly" in value.lower()
               and "secure" in value.lower() for value in cookies)
    owner_cookie = next(value.split(";", 1)[0] for value in cookies
                        if value.startswith(f"{SESSION_COOKIE_NAME}="))
    csrf_cookie = next(value.split(";", 1)[0] for value in cookies
                       if value.startswith(f"{CSRF_COOKIE_NAME}="))

    session_response = Response()
    session = get_session(request(
        app, "/api/auth/session", cookie=f"{owner_cookie}; {csrf_cookie}",
    ), session_response)
    assert session["authenticated"] is True
    csrf_token = session["csrf_token"]
    logout_response = Response()
    logout_result = logout(request(
        app, "/api/auth/logout", "POST",
        cookie=f"{owner_cookie}; {csrf_cookie}",
        headers=(("origin", public_origin), ("x-csrf-token", csrf_token)),
    ), logout_response)
    assert logout_result.status_code == 204
    assert get_session(request(
        app, "/api/auth/session", cookie=owner_cookie,
    ), Response())["authenticated"] is False


def test_current_codespaces_origin_completes_device_enrollment_when_available(monkeypatch, tmp_path):
    public_origin = _codespaces_frontend_origin()
    if public_origin is None:
        pytest.skip("Codespaces forwarding metadata is not available in this environment.")
    monkeypatch.setenv("OWNER_ALLOWED_ORIGINS", "https://stale-dashboard.example")
    app = FastAPI()
    app.include_router(auth_router)
    app.state.owner_device_store = OwnerDeviceStore(tmp_path / "owner-auth.sqlite3")
    code = app.state.owner_device_store.issue_enrollment_code()

    result, _response = enroll_direct(
        app, headers=(("origin", public_origin),), code=code,
    )
    assert result["authenticated"] is True


def test_unlisted_origin_is_rejected_when_codespaces_origin_is_configured(monkeypatch):
    monkeypatch.setenv("OWNER_ALLOWED_ORIGINS", "https://dashboard.example")
    monkeypatch.setenv("CODESPACE_NAME", "expert-disco-example123")
    monkeypatch.setenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")

    try:
        verify_same_origin(request(
            make_app(), "/api/auth/login", "POST",
            headers=(("origin", "https://attacker.example"),),
        ))
        raise AssertionError("An unlisted origin was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 403


def test_localhost_origin_is_rejected_when_only_public_codespaces_origin_is_allowed(monkeypatch):
    monkeypatch.setenv("OWNER_ALLOWED_ORIGINS", "https://expert-disco-pjj47pwxjjjvc96gj-5173.app.github.dev")
    monkeypatch.setenv("CODESPACE_NAME", "expert-disco-pjj47pwxjjjvc96gj")
    monkeypatch.setenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")

    for localhost_origin in ("http://localhost:5173", "https://localhost:5173"):
        with pytest.raises(HTTPException) as rejected:
            verify_same_origin(request(
                make_app(), "/api/auth/enroll", "POST",
                headers=(("origin", localhost_origin),),
            ))
        assert rejected.value.status_code == 403


def test_localhost_origin_remains_available_only_when_explicitly_allowed(monkeypatch):
    monkeypatch.setenv("OWNER_ALLOWED_ORIGINS", "http://localhost:5173")
    monkeypatch.delenv("CODESPACE_NAME", raising=False)
    monkeypatch.delenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", raising=False)

    verify_same_origin(request(
        make_app(), "/api/auth/login", "POST",
        headers=(("origin", "http://localhost:5173"),),
    ))


def test_local_vite_origin_is_allowed_only_in_non_codespaces_development(monkeypatch):
    monkeypatch.setenv("OWNER_ALLOWED_ORIGINS", "")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("CODESPACE_NAME", raising=False)
    monkeypatch.delenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", raising=False)

    verify_same_origin(request(
        make_app(), "/api/auth/enroll", "POST",
        headers=(("origin", "http://localhost:5173"),),
    ))

    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(HTTPException) as rejected:
        verify_same_origin(request(
            make_app(), "/api/auth/enroll", "POST",
            headers=(("origin", "http://localhost:5173"),),
        ))
    assert rejected.value.status_code == 403


def test_unauthorized_owner_cycle_cannot_call_engine():
    engine = CycleEngine()
    app = make_app(engine=engine)
    try:
        asyncio.run(start_owner_intelligence_cycle(request(
            app, "/api/owner/intelligence-cycle", "POST",
            headers=(("origin", ORIGIN),),
        )))
        raise AssertionError("Unauthenticated owner action was accepted.")
    except HTTPException as exc:
        assert exc.status_code == 401
    assert engine.run_calls == 0


def test_authenticated_cycle_endpoint_rejects_overlapping_requests():
    class BlockingEngine(CycleEngine):
        def __init__(self):
            super().__init__()
            self.started = threading.Event()
            self.release = threading.Event()

        def run_intelligence_cycle(self, cycle_id=None):
            self.run_calls += 1
            self.started.set()
            self.release.wait(timeout=2)
            self.progress = {"status": "COMPLETED", "cycle_id": cycle_id}
            self.finished.set()

    engine = BlockingEngine()
    app = make_app(engine=engine)
    code = app.state.owner_device_store.issue_enrollment_code()
    session_id, csrf, _ = app.state.owner_device_store.enroll(code)
    cookie = f"{SESSION_COOKIE_NAME}={session_id}; {CSRF_COOKIE_NAME}={csrf}"

    async def scenario():
        first = await start_owner_intelligence_cycle(request(
            app, "/api/owner/intelligence-cycle", "POST", cookie=cookie,
            headers=(("origin", ORIGIN), ("x-csrf-token", csrf)),
        ))
        assert first["status"] == "accepted"
        for _ in range(100):
            if engine.started.is_set():
                break
            await asyncio.sleep(0.01)
        assert engine.started.is_set()
        try:
            await start_owner_intelligence_cycle(request(
                app, "/api/owner/intelligence-cycle", "POST", cookie=cookie,
                headers=(("origin", ORIGIN), ("x-csrf-token", csrf)),
            ))
            raise AssertionError("Overlapping owner cycle was accepted.")
        except HTTPException as exc:
            assert exc.status_code == 409
        engine.release.set()
        # Poll the worker's thread-safe completion signal. Awaiting the
        # asyncio.Event from this direct-handler test can bind it after the
        # worker callback has already run on Python 3.14.
        for _ in range(300):
            if app.state.intelligence_cycle_done.is_set():
                break
            await asyncio.sleep(0.01)
        assert app.state.intelligence_cycle_done.is_set()

    asyncio.run(scenario())
    assert engine.run_calls == 1
