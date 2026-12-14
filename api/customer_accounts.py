"""Persistent customer identity and isolated paper-account storage."""

from __future__ import annotations

import hashlib
import hmac
import math
import fcntl
import os
import secrets
import sqlite3
import stat
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError


class CustomerAccountError(Exception):
    """Customer account or session operation failed safely."""


class CustomerAccountStore:
    SESSION_TTL_SECONDS = 60 * 60 * 24 * 7

    def __init__(self, database_path="data/customer_accounts/customers.sqlite3"):
        self.database_path = str(database_path)
        database = Path(self.database_path)
        database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(database.parent, 0o700)
        self._secure_file(database)
        self._hasher = PasswordHasher()
        self._dummy_password_hash = self._hasher.hash(secrets.token_urlsafe(32))
        with self._connect() as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS customers (
                    customer_id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    password_hash TEXT NOT NULL,
                    starting_balance_usd REAL NOT NULL CHECK (starting_balance_usd > 0),
                    created_at TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS customer_sessions (
                    session_digest TEXT PRIMARY KEY,
                    customer_id TEXT NOT NULL REFERENCES customers(customer_id) ON DELETE CASCADE,
                    csrf_digest TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS customer_login_attempts (
                    source_digest TEXT NOT NULL,
                    attempted_at REAL NOT NULL
                )
            """)

    @staticmethod
    def _secure_file(path: Path) -> None:
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(
                path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | nofollow, 0o600,
            )
        except FileExistsError:
            descriptor = os.open(path, os.O_RDONLY | nofollow)
            try:
                if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                    raise CustomerAccountError("Customer storage path must be a regular file.")
                os.fchmod(descriptor, 0o600)
            finally:
                os.close(descriptor)
        else:
            os.close(descriptor)

    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _balance(value) -> float:
        if isinstance(value, bool):
            raise CustomerAccountError("Starting balance must be a positive finite amount.")
        try:
            amount = float(value)
        except (TypeError, ValueError) as exc:
            raise CustomerAccountError("Starting balance must be a positive finite amount.") from exc
        if not math.isfinite(amount) or amount <= 0:
            raise CustomerAccountError("Starting balance must be a positive finite amount.")
        return amount

    def register(self, email: str, password: str, starting_balance_usd: float) -> dict:
        if not isinstance(email, str) or len(email.strip()) > 254 or "@" not in email:
            raise CustomerAccountError("A valid email address is required.")
        email = email.strip().lower()
        if not isinstance(password, str) or not 12 <= len(password) <= 1024:
            raise CustomerAccountError("Password must contain between 12 and 1024 characters.")
        balance = self._balance(starting_balance_usd)
        customer_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        password_hash = self._hasher.hash(password)
        try:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO customers VALUES (?, ?, ?, ?, ?)",
                    (customer_id, email, password_hash, balance, created_at),
                )
        except sqlite3.IntegrityError as exc:
            raise CustomerAccountError("An account already exists for this email address.") from exc
        return {
            "customer_id": customer_id,
            "email": email,
            "starting_balance_usd": balance,
            "created_at": created_at,
        }

    def authenticate(self, email: str, password: str) -> dict | None:
        if not isinstance(email, str) or not isinstance(password, str):
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT customer_id, email, password_hash, starting_balance_usd, created_at "
                "FROM customers WHERE email = ? COLLATE NOCASE",
                (email.strip().lower(),),
            ).fetchone()
        if row is None:
            # Use a dummy Argon2 verification to reduce account-enumeration timing differences.
            try:
                self._hasher.verify(self._dummy_password_hash, password)
            except (VerifyMismatchError, VerificationError, InvalidHashError, TypeError):
                pass
            return None
        try:
            valid = self._hasher.verify(row[2], password)
        except (VerifyMismatchError, VerificationError, InvalidHashError, TypeError):
            valid = False
        if not valid:
            return None
        return {
            "customer_id": row[0], "email": row[1],
            "starting_balance_usd": row[3], "created_at": row[4],
        }

    def allow_login_attempt(self, source: str, *, now: float, limit: int = 5, window_seconds: int = 900) -> bool:
        source_digest = self._digest(source or "unknown")
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM customer_login_attempts WHERE attempted_at <= ?",
                (now - window_seconds,),
            )
            count = connection.execute(
                "SELECT COUNT(*) FROM customer_login_attempts WHERE source_digest = ?",
                (source_digest,),
            ).fetchone()[0]
            if count >= limit:
                return False
            connection.execute(
                "INSERT INTO customer_login_attempts VALUES (?, ?)",
                (source_digest, now),
            )
        return True

    def clear_login_attempts(self, source: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM customer_login_attempts WHERE source_digest = ?",
                (self._digest(source or "unknown"),),
            )

    def create_session(self, customer_id: str) -> tuple[str, str, str]:
        session_id = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(seconds=self.SESSION_TTL_SECONDS)).isoformat()
        with self._connect() as connection:
            exists = connection.execute(
                "SELECT 1 FROM customers WHERE customer_id = ?", (customer_id,),
            ).fetchone()
            if exists is None:
                raise CustomerAccountError("Customer account is unavailable.")
            connection.execute(
                "DELETE FROM customer_sessions WHERE expires_at <= ?", (now.isoformat(),),
            )
            connection.execute(
                "INSERT INTO customer_sessions VALUES (?, ?, ?, ?, ?)",
                (self._digest(session_id), customer_id, self._digest(csrf_token), expires_at, now.isoformat()),
            )
        return session_id, csrf_token, expires_at

    def get_session(self, session_id: str | None) -> dict | None:
        if not isinstance(session_id, str) or not session_id:
            return None
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            row = connection.execute(
                """SELECT s.customer_id, s.csrf_digest, s.expires_at, c.email,
                          c.starting_balance_usd
                   FROM customer_sessions s JOIN customers c USING(customer_id)
                   WHERE s.session_digest = ? AND s.expires_at > ?""",
                (self._digest(session_id), now),
            ).fetchone()
            connection.execute("DELETE FROM customer_sessions WHERE expires_at <= ?", (now,))
        if row is None:
            return None
        return {
            "customer_id": row[0], "csrf_digest": row[1],
            "expires_at": row[2], "email": row[3],
            "starting_balance_usd": row[4],
        }

    def rotate_csrf(self, session_id: str | None) -> str | None:
        if not isinstance(session_id, str) or not session_id:
            return None
        token = secrets.token_urlsafe(32)
        with self._connect() as connection:
            result = connection.execute(
                "UPDATE customer_sessions SET csrf_digest = ? WHERE session_digest = ? AND expires_at > ?",
                (self._digest(token), self._digest(session_id), datetime.now(timezone.utc).isoformat()),
            )
            if result.rowcount != 1:
                return None
        return token

    def update_starting_balance(self, customer_id: str, amount) -> None:
        amount = self._balance(amount)
        with self._connect() as connection:
            result = connection.execute(
                "UPDATE customers SET starting_balance_usd = ? WHERE customer_id = ?",
                (amount, customer_id),
            )
            if result.rowcount != 1:
                raise CustomerAccountError("Customer account is unavailable.")

    def delete_session(self, session_id: str | None) -> None:
        if isinstance(session_id, str) and session_id:
            with self._connect() as connection:
                connection.execute(
                    "DELETE FROM customer_sessions WHERE session_digest = ?",
                    (self._digest(session_id),),
                )


class CustomerPortfolioRegistry:
    """Resolve authenticated IDs to isolated, cross-worker-serialized SQLite ledgers."""

    def __init__(self, root="data/customer_portfolios"):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)
    @staticmethod
    def _normalize_id(customer_id: str) -> str:
        try:
            return str(uuid.UUID(customer_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise CustomerAccountError("Customer account identity is invalid.") from exc

    @contextmanager
    def account(self, customer_id: str, starting_balance_usd: float):
        """Lock and reload one customer ledger for the full read or write operation."""
        normalized_id = self._normalize_id(customer_id)
        lock_path = self.root / f"{normalized_id}.lock"
        database_path = self.root / f"{normalized_id}.sqlite3"
        CustomerAccountStore._secure_file(database_path)
        descriptor = os.open(
            lock_path,
            os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(descriptor, "r+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            from agents.portfolio_manager import PortfolioManager
            from agents.trade_executor import PaperTradeExecutor

            executor = PaperTradeExecutor(starting_balance_usd=starting_balance_usd)
            manager = PortfolioManager(executor=executor, database_path=str(database_path))
            try:
                yield manager
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def verify_customer_action(request, session: dict) -> None:
    from fastapi import HTTPException
    from api.owner_auth import verify_same_origin

    verify_same_origin(request)
    token = request.headers.get("x-csrf-token", "")
    candidate = CustomerAccountStore._digest(token) if token else ""
    if not hmac.compare_digest(candidate, session["csrf_digest"]):
        raise HTTPException(status_code=403, detail="CSRF validation failed.")
