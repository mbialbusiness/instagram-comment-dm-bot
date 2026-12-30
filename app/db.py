"""SQLite storage with automatic migrations. Everything the bot knows stays in this one file."""

from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Add new migrations at the END. Never edit one that has been released.
MIGRATIONS: list[str] = [
    """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    -- Comments that were answered. Kept so nobody is answered twice. Comment text is never stored.
    CREATE TABLE comments (
        comment_id TEXT PRIMARY KEY, user_id TEXT, username TEXT, campaign_id TEXT,
        private_at TEXT, public_at TEXT, created_at TEXT NOT NULL);
    CREATE TABLE users (
        user_id TEXT PRIMARY KEY, username TEXT, state TEXT NOT NULL DEFAULT 'new', campaign_id TEXT,
        last_message_at TEXT, opted_out_at TEXT, email TEXT, email_verified INTEGER NOT NULL DEFAULT 0,
        consent_text TEXT, email_at TEXT, code_hash TEXT, code_expires TEXT, tries INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL);
    CREATE TABLE seen (key TEXT PRIMARY KEY, at TEXT NOT NULL);
    -- Webhook events waiting to be processed. A row is removed only after it was handled.
    CREATE TABLE inbox (id INTEGER PRIMARY KEY, payload TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL);
    CREATE TABLE queue (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, ref TEXT NOT NULL, user_id TEXT,
        payload TEXT NOT NULL, expires_at TEXT NOT NULL, next_at TEXT NOT NULL, UNIQUE (kind, ref));
    -- Daily cap room held for flows in progress.
    CREATE TABLE flows (user_id TEXT PRIMARY KEY, reserved INTEGER NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE followups (user_id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL, due_at TEXT NOT NULL);
    -- One row per call to Meta: no request or response bodies, no user ids.
    CREATE TABLE api_log (id INTEGER PRIMARY KEY, action TEXT NOT NULL, is_send INTEGER NOT NULL,
        status INTEGER, code INTEGER, subcode INTEGER, error TEXT, created_at TEXT NOT NULL);
    CREATE INDEX api_log_day ON api_log (is_send, created_at);
    CREATE TABLE email_log (id INTEGER PRIMARY KEY, user_id TEXT, address_hash TEXT NOT NULL,
        kind TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE pacing (id INTEGER PRIMARY KEY CHECK (id = 1), next_at REAL NOT NULL);
    CREATE TABLE breaker (id INTEGER PRIMARY KEY CHECK (id = 1), failures INTEGER NOT NULL, paused_until TEXT);
    """,
]


class SchemaTooNew(RuntimeError):
    """The database was written by a newer version of the bot."""


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or now_utc()).astimezone(timezone.utc).isoformat(timespec="microseconds")


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA secure_delete = ON")  # deleted personal data is overwritten
        self._migrate()
        self.run("INSERT OR IGNORE INTO meta VALUES ('installed_at', ?)", iso())

    def _migrate(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise SchemaTooNew(f"Database version {version} is newer than this bot supports ({len(MIGRATIONS)}). "
                               "Restore the backup taken before the update, or run the newer version.")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            try:
                self._conn.executescript(f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
            except sqlite3.Error:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def run(self, sql: str, *params) -> int:
        with self._lock:
            return self._conn.execute(sql, params).rowcount

    def one(self, sql: str, *params) -> dict | None:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def all(self, sql: str, *params) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def installed_at(self) -> datetime:
        return parse_time(self.one("SELECT value FROM meta WHERE key = 'installed_at'")["value"])

    # ---- de-duplication
    def was_seen(self, key: str) -> bool:
        return self.one("SELECT 1 FROM seen WHERE key = ?", key) is not None

    def mark_seen(self, key: str) -> bool:
        return self.run("INSERT OR IGNORE INTO seen VALUES (?, ?)", key, iso()) == 1

    def claim_message(self, user_id: str, text: str, sent_at: datetime, source: str) -> bool:
        """False if the other route (webhook or poller) already took this message.

        Meta gives one message different ids on the two routes, so match sender, text and send time.
        """
        body = (text or "").strip().lower()
        if not body:
            return True
        other = {"webhook": "poller", "poller": "webhook"}[source]
        tail, second = f"{user_id}:{sha(body)[:16]}", int(sent_at.timestamp())
        keys = [f"fp:{other}:{tail}:{t}" for t in range(second - 15, second + 16)]
        with self._lock:
            if self.one(f"SELECT 1 FROM seen WHERE key IN ({','.join('?' * len(keys))})", *keys):
                return False
            self.mark_seen(f"fp:{source}:{tail}:{second}")
        return True

    # ---- users and opt-out
    def user(self, user_id: str) -> dict | None:
        return self.one("SELECT * FROM users WHERE user_id = ?", user_id)

    def user_by_username(self, username: str) -> dict | None:
        return self.one("SELECT * FROM users WHERE lower(username) = lower(?)", username)

    def save_user(self, user_id: str, **fields) -> None:
        fields["updated_at"] = iso()
        names = list(fields)  # column names come from this code, never from input
        self.run(
            f"INSERT INTO users (user_id, {', '.join(names)}) VALUES (?, {', '.join('?' * len(names))}) "
            f"ON CONFLICT (user_id) DO UPDATE SET {', '.join(f'{n} = excluded.{n}' for n in names)}",
            user_id, *fields.values())

    def opt_out(self, user_id: str) -> None:
        with self._lock:
            self.save_user(user_id, opted_out_at=iso())
            for table in ("flows", "followups", "queue"):
                self.run(f"DELETE FROM {table} WHERE user_id = ?", user_id)

    def is_opted_out(self, user_id: str | None, username: str | None = None) -> bool:
        return self.one(
            "SELECT 1 FROM users WHERE opted_out_at IS NOT NULL AND (user_id = ? OR lower(username) = lower(?))",
            user_id or "", username or "") is not None

    # ---- sending: log, cap, pacing, breaker
    def log_call(self, action: str, is_send: bool, status: int | None, code: int | None = None,
                 subcode: int | None = None, error: str | None = None) -> None:
        self.run("INSERT INTO api_log (action, is_send, status, code, subcode, error, created_at) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)", action, int(is_send), status, code, subcode,
                 (error or "")[:300] or None, iso())

    def sends_today(self) -> int:
        start = iso(now_utc().replace(hour=0, minute=0, second=0, microsecond=0))
        return self.one("SELECT count(*) n FROM api_log WHERE is_send = 1 AND status BETWEEN 200 AND 299 "
                        "AND created_at >= ?", start)["n"]

    def reserved(self, hold_hours: float) -> int:
        self.run("DELETE FROM flows WHERE updated_at < ? OR reserved <= 0",
                 iso(now_utc() - timedelta(hours=hold_hours)))
        return self.one("SELECT coalesce(sum(reserved), 0) n FROM flows")["n"]

    def reserve_flow(self, user_id: str, cost: int, cap: int, hold_hours: float) -> bool:
        """Hold room for a whole flow, or refuse if it could not finish within today's cap."""
        with self._lock:
            self.run("DELETE FROM flows WHERE user_id = ?", user_id)
            held = self.reserved(hold_hours)
            if self.sends_today() + held + cost > cap:
                return False
            self.run("INSERT INTO flows VALUES (?, ?, ?)", user_id, cost, iso())
            return True

    def use_reservation(self, user_id: str) -> None:
        self.run("UPDATE flows SET reserved = reserved - 1, updated_at = ? WHERE user_id = ?", iso(), user_id)

    def release_flow(self, user_id: str) -> None:
        self.run("DELETE FROM flows WHERE user_id = ?", user_id)

    def reserve_send_slot(self, min_seconds: float, max_seconds: float) -> float:
        """Book the next send slot and return how long to wait for it."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self.one("SELECT next_at FROM pacing WHERE id = 1")
                now = time.time()
                slot = max(now, row["next_at"] if row else 0.0)
                self.run("INSERT OR REPLACE INTO pacing VALUES (1, ?)",
                         slot + random.uniform(min_seconds, max_seconds))
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
        return slot - now

    def paused_until(self) -> datetime | None:
        row = self.one("SELECT paused_until FROM breaker WHERE id = 1")
        until = parse_time(row["paused_until"]) if row else None
        return until if until and until > now_utc() else None

    def record_restriction(self) -> bool:
        """Count a Meta restriction error. Three in a row pause all sending for six hours."""
        with self._lock:
            row = self.one("SELECT failures FROM breaker WHERE id = 1")
            failures = (row["failures"] if row else 0) + 1
            until = iso(now_utc() + timedelta(hours=6)) if failures >= 3 else None
            self.run("INSERT OR REPLACE INTO breaker VALUES (1, ?, ?)", failures, until)
        return until is not None

    def reset_breaker(self) -> None:
        self.run("DELETE FROM breaker")

    # ---- queue
    def enqueue(self, kind: str, ref: str, user_id: str | None, payload: dict, expires_at: datetime) -> None:
        self.run("INSERT OR IGNORE INTO queue (kind, ref, user_id, payload, expires_at, next_at) "
                 "VALUES (?, ?, ?, ?, ?, ?)", kind, ref, user_id, json.dumps(payload), iso(expires_at), iso())

    # ---- retention: logs only. Opt-outs, emails and answered comments are never touched here.
    def delete_old_logs(self, days: int) -> int:
        cutoff = iso(now_utc() - timedelta(days=days))
        return sum(self.run(f"DELETE FROM {table} WHERE created_at < ?", cutoff)
                   for table in ("api_log", "email_log", "inbox"))
