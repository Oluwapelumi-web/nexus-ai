"""Persistent, single-device owner authentication and CSRF protection."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from fastapi import HTTPException, Request


SESSION_COOKIE_NAME = "nexus_owner_session"
CSRF_COOKIE_NAME = "nexus_owner_csrf"
OWNER_DEVICE_TTL_SECONDS = 10 * 365 * 24 * 60 * 60
ENROLLMENT_CODE_TTL_SECONDS = 10 * 60
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_passwordless_store_path = _PROJECT_ROOT / "data" / "nexus_owner_auth.sqlite3"
load_dotenv()
logger = logging.getLogger(__name__)


class OwnerDeviceError(ValueError):
    """Owner-device enrollment or persistence operation failed."""


@dataclass(frozen=True)
class OwnerDeviceSession:
    credential_hash: str
    csrf_digest: str
    expires_at: str


class OwnerDeviceStore:
    """Persist one owner device, storing only hashes of bearer secrets."""

    def __init__(self, database_path: str | Path | None = None, *, clock=time.time):
        self.database_path = Path(database_path or _passwordless_store_path)
        self.clock = clock
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._prepare_private_database_file()
        self._initialize()

    def _prepare_private_database_file(self):
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.database_path, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)

    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self):
        with self._connection() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS owner_enrollment (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    code_hash TEXT NOT NULL,
                    expires_at REAL NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS owner_devices (
                    device_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    credential_hash TEXT NOT NULL UNIQUE,
                    csrf_digest TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    revoked_at REAL
                )
            """)
            connection.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS owner_one_active_device
                ON owner_devices ((1)) WHERE revoked_at IS NULL
            """)

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def issue_enrollment_code(self, *, ttl_seconds: int = ENROLLMENT_CODE_TTL_SECONDS) -> str:
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds <= 0:
            raise ValueError("Enrollment-code lifetime must be positive.")
        now = self.clock()
        code = secrets.token_urlsafe(24)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE owner_devices SET revoked_at = ? WHERE revoked_at IS NULL AND expires_at <= ?",
                (now, now),
            )
            active = connection.execute(
                "SELECT 1 FROM owner_devices WHERE revoked_at IS NULL AND expires_at > ? LIMIT 1",
                (now,),
            ).fetchone()
            if active:
                raise OwnerDeviceError("An owner device is already registered; revoke it before pairing another.")
            connection.execute(
                "INSERT INTO owner_enrollment(singleton, code_hash, expires_at) VALUES (1, ?, ?) "
                "ON CONFLICT(singleton) DO UPDATE SET code_hash=excluded.code_hash, expires_at=excluded.expires_at",
                (self._digest(code), now + ttl_seconds),
            )
        return code

    def enroll(self, code: str) -> tuple[str, str, str]:
        if not isinstance(code, str) or not 20 <= len(code) <= 256:
            raise OwnerDeviceError("Enrollment code is invalid or expired.")
        now = self.clock()
        credential = secrets.token_urlsafe(48)
        csrf_token = secrets.token_urlsafe(32)
        expires_at_epoch = now + OWNER_DEVICE_TTL_SECONDS
        expires_at = datetime.fromtimestamp(expires_at_epoch, timezone.utc).isoformat()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE owner_devices SET revoked_at = ? WHERE revoked_at IS NULL AND expires_at <= ?",
                (now, now),
            )
            enrollment = connection.execute(
                "SELECT code_hash, expires_at FROM owner_enrollment WHERE singleton = 1"
            ).fetchone()
            if (not enrollment or enrollment["expires_at"] <= now
                    or not hmac.compare_digest(enrollment["code_hash"], self._digest(code))):
                if enrollment and enrollment["expires_at"] <= now:
                    connection.execute("DELETE FROM owner_enrollment WHERE singleton = 1")
                raise OwnerDeviceError("Enrollment code is invalid or expired.")
            active = connection.execute(
                "SELECT 1 FROM owner_devices WHERE revoked_at IS NULL AND expires_at > ? LIMIT 1",
                (now,),
            ).fetchone()
            if active:
                raise OwnerDeviceError("An owner device is already registered; revoke it before pairing another.")
            connection.execute(
                "INSERT INTO owner_devices(credential_hash, csrf_digest, created_at, expires_at) "
                "VALUES (?, ?, ?, ?)",
                (self._digest(credential), self._digest(csrf_token), now, expires_at_epoch),
            )
            connection.execute("DELETE FROM owner_enrollment WHERE singleton = 1")
        return credential, csrf_token, expires_at

    def get(self, credential: str | None) -> OwnerDeviceSession | None:
        if not isinstance(credential, str) or not credential:
            return None
        credential_hash = self._digest(credential)
        now = self.clock()
        with self._connection() as connection:
            row = connection.execute(
                "SELECT credential_hash, csrf_digest, expires_at FROM owner_devices "
                "WHERE credential_hash = ? AND revoked_at IS NULL AND expires_at > ?",
                (credential_hash, now),
            ).fetchone()
        if row is None:
            return None
        return OwnerDeviceSession(
            credential_hash=row["credential_hash"], csrf_digest=row["csrf_digest"],
            expires_at=datetime.fromtimestamp(row["expires_at"], timezone.utc).isoformat(),
        )

    def rotate_csrf(self, credential: str) -> str | None:
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE owner_devices SET csrf_digest = ? WHERE credential_hash = ? "
                "AND revoked_at IS NULL AND expires_at > ?",
                (self._digest(token), self._digest(credential), now),
            )
        return token if cursor.rowcount == 1 else None

    def csrf_is_valid(self, credential: str, csrf_token: str | None) -> bool:
        if not isinstance(csrf_token, str) or not csrf_token:
            return False
        session = self.get(credential)
        if session is None:
            return False
        return hmac.compare_digest(session.csrf_digest, self._digest(csrf_token))

    def revoke(self, credential: str | None) -> bool:
        if not isinstance(credential, str) or not credential:
            return False
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE owner_devices SET revoked_at = ? WHERE credential_hash = ? AND revoked_at IS NULL",
                (self.clock(), self._digest(credential)),
            )
        return cursor.rowcount == 1

    def revoke_registered_device(self) -> bool:
        """Terminal recovery operation for a lost owner browser device."""
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE owner_devices SET revoked_at = ? WHERE revoked_at IS NULL",
                (self.clock(),),
            )
        return cursor.rowcount == 1


def cookie_secure() -> bool:
    configured = os.getenv("OWNER_COOKIE_SECURE", "").strip().lower()
    if configured in {"1", "true", "yes", "on"}:
        return True
    if configured in {"0", "false", "no", "off"}:
        return False
    # Codespaces serves the forwarded dashboard over HTTPS even when the app's
    # local environment setting is "development". Keep browser session cookies
    # Secure for that public HTTPS origin by default.
    if _codespaces_frontend_origin():
        return True
    return os.getenv("ENVIRONMENT", "development").strip().lower() not in {
        "development", "dev", "test",
    }


def cookie_samesite() -> str:
    configured = os.getenv("OWNER_COOKIE_SAMESITE", "lax").strip().lower()
    return configured if configured in {"lax", "strict"} else "lax"


def _codespaces_frontend_origin() -> str | None:
    """Return the exact forwarded Vite origin for this Codespace, when present."""
    name = os.getenv("CODESPACE_NAME", "").strip().lower()
    domain = os.getenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "").strip().lower().strip(".")
    if (not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name)
            or not re.fullmatch(
                r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+",
                domain,
            )):
        return None
    return f"https://{name}-5173.{domain}"


def verify_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    configured_origins = {
        item.strip().rstrip("/")
        for item in os.getenv("OWNER_ALLOWED_ORIGINS", "").split(",")
        if item.strip()
    }
    codespaces_origin = _codespaces_frontend_origin()
    allowed = set(configured_origins)
    if codespaces_origin:
        allowed.add(codespaces_origin)
    elif os.getenv("ENVIRONMENT", "development").strip().lower() in {
        "development", "dev", "test",
    }:
        # The Vite dev server proxies to FastAPI, so request.url reflects the
        # backend target rather than the browser's localhost frontend origin.
        # Permit only exact loopback Vite origins when Codespaces metadata is
        # absent; Codespaces requests must use the derived public HTTPS origin.
        allowed.update({
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        })
    request_origin = f"{request.url.scheme}://{request.url.netloc}".rstrip("/")
    effective_allowed = allowed or {request_origin}
    normalized_origin = origin.rstrip("/") if origin else None
    accepted = bool(normalized_origin and normalized_origin in effective_allowed)

    def safe_origin_label(value):
        try:
            parsed = urlsplit(value or "")
            if (parsed.scheme in {"http", "https"} and parsed.netloc
                    and not parsed.username and not parsed.password):
                return f"{parsed.scheme}://{parsed.netloc}"[:200]
        except ValueError:
            pass
        return None

    try:
        parsed_host = urlsplit(f"//{request.headers.get('host', '')}")
        safe_host = parsed_host.netloc[:200] if parsed_host.netloc and not parsed_host.username and not parsed_host.password else None
    except ValueError:
        safe_host = None

    referrer = request.headers.get("referer")
    try:
        parsed_referrer = urlsplit(referrer or "")
        referrer_origin = (
            f"{parsed_referrer.scheme}://{parsed_referrer.netloc}"
            if parsed_referrer.scheme in {"http", "https"}
            and parsed_referrer.netloc and not parsed_referrer.username
            and not parsed_referrer.password else None
        )
    except ValueError:
        referrer_origin = None
    log_fields = {
        "decision": "accepted" if accepted else "rejected",
        "origin": safe_origin_label(normalized_origin),
        "referrer_origin": referrer_origin[:200] if referrer_origin else None,
        "sec_fetch_site": request.headers.get("sec-fetch-site", "")[:40] or None,
        "host": safe_host,
        "method": request.method[:12],
        "path": request.url.path[:160],
        "allowed_origin_match": accepted,
        "origin_header_present": bool(origin),
        "configured_origin_match": bool(normalized_origin and normalized_origin in configured_origins),
        "codespaces_origin_match": bool(normalized_origin and codespaces_origin and normalized_origin == codespaces_origin),
        "codespaces_origin_configured": codespaces_origin is not None,
    }
    if not accepted:
        logger.warning("same-origin request validation rejected request: %s", log_fields)
        raise HTTPException(status_code=403, detail="Same-origin request required.")
    logger.debug("same-origin request validation accepted request: %s", log_fields)


def require_owner(request: Request) -> OwnerDeviceSession:
    store = getattr(request.app.state, "owner_device_store", None)
    credential = request.cookies.get(SESSION_COOKIE_NAME)
    session = store.get(credential) if isinstance(store, OwnerDeviceStore) else None
    if session is None:
        raise HTTPException(status_code=401, detail="Owner device registration required.")
    return session


def require_owner_action(request: Request) -> OwnerDeviceSession:
    verify_same_origin(request)
    session = require_owner(request)
    store = request.app.state.owner_device_store
    credential = request.cookies.get(SESSION_COOKIE_NAME)
    csrf_header = request.headers.get("x-csrf-token", "")
    csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME, "")
    if (not hmac.compare_digest(csrf_header, csrf_cookie)
            or not store.csrf_is_valid(credential, csrf_header)):
        raise HTTPException(status_code=403, detail="CSRF validation failed.")
    return session
