"""SQLite storage helpers: connection, schema init, ids, timestamps and canonical JSON.

Canonical JSON (sorted keys, compact separators, UTF-8 kept as-is) is used everywhere a
hash is computed, so the same logical content always produces the same sha256.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def connect(path: str) -> sqlite3.Connection:
    """Open a connection with Row factory and foreign keys on.

    WAL is deliberately not enabled: the service is single-process and a plain rollback
    journal keeps the database a single file that is easy to inspect and ship.
    `isolation_level=None` puts sqlite3 in autocommit mode; multi-statement operations
    use explicit `transaction(conn)` blocks so atomicity is visible in the code.
    """
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = DELETE")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Apply schema.sql. Every statement is IF NOT EXISTS / INSERT OR IGNORE, so this is idempotent."""
    conn.executescript(SCHEMA_PATH.read_text())


def schema_version(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    return row["value"] if row else None


class transaction:
    """`with transaction(conn):` -> BEGIN IMMEDIATE ... COMMIT, ROLLBACK on any exception.

    Nested use is a no-op on the inner level (the outer transaction owns commit/rollback).
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.owner = False

    def __enter__(self):
        if not self.conn.in_transaction:
            self.conn.execute("BEGIN IMMEDIATE")
            self.owner = True
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        if not self.owner:
            return False
        if exc_type is None:
            self.conn.execute("COMMIT")
        else:
            self.conn.execute("ROLLBACK")
        return False


def now_iso() -> str:
    """UTC timestamp, ISO-8601 with microseconds and a 'Z' suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_id(prefix: str) -> str:
    """Opaque id like 'ds_1a2b3c4d5e6f' (prefix + 12 random hex chars)."""
    return f"{prefix}_{secrets.token_hex(6)}"


def dumps(obj) -> str:
    """Canonical JSON: sort_keys, compact separators, ensure_ascii=False."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def loads(text: str | None):
    return None if text is None else json.loads(text)


def sha256_json(obj) -> str:
    return hashlib.sha256(dumps(obj).encode("utf-8")).hexdigest()


def audit(conn: sqlite3.Connection, actor: str, action: str, target: str | None, detail=None) -> None:
    """Append one audit_log row. Called inside the mutating transaction so it commits/rolls back with it."""
    conn.execute(
        "INSERT INTO audit_log (at, actor, action, target, detail_json) VALUES (?,?,?,?,?)",
        (now_iso(), actor, action, target, dumps(detail) if detail is not None else None),
    )
