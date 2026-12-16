"""Small SQLite store for OAuth state and the login log.

Kept in DATA_DIR so it survives restarts (on Azure, /home is persistent).
Holds no Shioaji keys: those live in the secret store.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator

from .config import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS clients (client_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pending (id TEXT PRIMARY KEY, data TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS codes (code TEXT PRIMARY KEY, data TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS refresh (token_hash TEXT PRIMARY KEY, data TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS logins (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, ip TEXT, kind TEXT NOT NULL, ok INTEGER NOT NULL
);
"""


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    config.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.data_dir / "state.db", timeout=10)
    try:
        conn.executescript(_SCHEMA)
        yield conn
        conn.commit()
    finally:
        conn.close()


# ---- key/value ----
def kv_get(key: str, default: str | None = None) -> str | None:
    with _db() as db:
        row = db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def kv_set(key: str, value: str) -> None:
    with _db() as db:
        db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", (key, value))


def kv_delete(key: str) -> None:
    with _db() as db:
        db.execute("DELETE FROM kv WHERE key = ?", (key,))


def token_version() -> int:
    """Bumped to invalidate every issued token at once."""
    return int(kv_get("token_version", "1") or 1)


def revoke_all_tokens() -> int:
    version = token_version() + 1
    kv_set("token_version", str(version))
    with _db() as db:
        db.execute("DELETE FROM refresh")
        db.execute("DELETE FROM codes")
    return version


# ---- generic expiring tables ----
def put(table: str, key: str, data: dict[str, Any], ttl: float | None = None) -> None:
    assert table in ("clients", "pending", "codes", "refresh")
    payload = json.dumps(data)
    with _db() as db:
        if table == "clients":
            db.execute("INSERT OR REPLACE INTO clients (client_id, data) VALUES (?, ?)", (key, payload))
        else:
            col = {"pending": "id", "codes": "code", "refresh": "token_hash"}[table]
            db.execute(
                f"INSERT OR REPLACE INTO {table} ({col}, data, expires) VALUES (?, ?, ?)",
                (key, payload, time.time() + (ttl or 0)),
            )


def get(table: str, key: str) -> dict[str, Any] | None:
    assert table in ("clients", "pending", "codes", "refresh")
    with _db() as db:
        if table == "clients":
            row = db.execute("SELECT data FROM clients WHERE client_id = ?", (key,)).fetchone()
            return json.loads(row[0]) if row else None
        col = {"pending": "id", "codes": "code", "refresh": "token_hash"}[table]
        row = db.execute(f"SELECT data, expires FROM {table} WHERE {col} = ?", (key,)).fetchone()
    if not row or row[1] < time.time():
        return None
    return json.loads(row[0])


def delete(table: str, key: str) -> None:
    assert table in ("pending", "codes", "refresh")
    col = {"pending": "id", "codes": "code", "refresh": "token_hash"}[table]
    with _db() as db:
        db.execute(f"DELETE FROM {table} WHERE {col} = ?", (key,))


def purge_expired() -> None:
    now = time.time()
    with _db() as db:
        for table in ("pending", "codes", "refresh"):
            db.execute(f"DELETE FROM {table} WHERE expires < ?", (now,))


# ---- login log and lockout ----
def record_login(ip: str | None, kind: str, ok: bool) -> None:
    with _db() as db:
        db.execute("INSERT INTO logins (ts, ip, kind, ok) VALUES (?, ?, ?, ?)", (time.time(), ip, kind, int(ok)))
        db.execute("DELETE FROM logins WHERE id NOT IN (SELECT id FROM logins ORDER BY id DESC LIMIT 200)")


def recent_logins(limit: int = 20) -> list[dict[str, Any]]:
    with _db() as db:
        rows = db.execute("SELECT ts, ip, kind, ok FROM logins ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{"ts": r[0], "ip": r[1], "kind": r[2], "ok": bool(r[3])} for r in rows]


def locked_until() -> float:
    """Single-user lockout: N failures within the window lock every login form."""
    window_start = time.time() - config.lockout_seconds
    with _db() as db:
        rows = db.execute(
            "SELECT ts, ok FROM logins WHERE ts > ? ORDER BY id DESC", (window_start,)
        ).fetchall()
    failures: list[float] = []
    for ts, ok in rows:
        if ok:
            break  # failures before the latest success do not count
        failures.append(ts)
    if len(failures) >= config.max_login_failures:
        return failures[0] + config.lockout_seconds  # counted from the latest failure
    return 0.0
