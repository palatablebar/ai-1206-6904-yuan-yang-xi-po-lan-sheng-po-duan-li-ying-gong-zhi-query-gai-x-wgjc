"""SQLite WAL storage engine and atomic JSON persistence primitives."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class OptimisticLockError(RuntimeError):
    """Raised when a stale lexicon version attempts to overwrite a newer edition."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        super().__init__(
            f"Stale version conflict: expected={expected_version}, active={actual_version}"
        )
        self.expected_version = expected_version
        self.actual_version = actual_version
        self.reason_code = "STALE_VERSION_CONFLICT"


@dataclass(frozen=True)
class WalSchemaInfo:
    """Metadata describing the initialized SQLite WAL store."""

    db_path: str
    journal_mode: str
    synchronous_mode: str
    schema_version: int


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted with trailing Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json_bytes(payload: Any) -> bytes:
    """Serialize payload into deterministic sorted UTF-8 JSON bytes."""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def compute_config_hash(payload: Any, version: int) -> str:
    """Compute SHA-256 fingerprint binding lexicon rules and monotonic version."""
    hasher = hashlib.sha256()
    hasher.update(str(version).encode("utf-8"))
    hasher.update(b":")
    hasher.update(canonical_json_bytes(payload))
    return hasher.hexdigest()


def atomic_write_json(target_path: str | Path, payload: Any) -> str:
    """Write JSON atomically via same-directory temp file, fsync, and os.replace."""
    dest = Path(target_path)
    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class SqliteWalStore:
    """SQLite connection manager configured with WAL journaling and IMMEDIATE transactions."""

    SCHEMA_VERSION = 1

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        if str(self.db_path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 10000;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS lexicon_editions (
                    version INTEGER PRIMARY KEY,
                    edition_label TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    rules_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    parent_version INTEGER,
                    created_at TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS lexicon_state (
                    state_key TEXT PRIMARY KEY,
                    active_version INTEGER NOT NULL,
                    active_config_hash TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS invalidation_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    target_module TEXT NOT NULL,
                    acknowledged_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS hawser_receipts (
                    receipt_id TEXT PRIMARY KEY,
                    query_id TEXT NOT NULL,
                    raw_query TEXT NOT NULL,
                    lexicon_version INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    blocked_count INTEGER NOT NULL,
                    receipt_json TEXT NOT NULL,
                    digest_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_receipts_version
                    ON hawser_receipts(lexicon_version, created_at);
                """
            )
        finally:
            conn.close()

    @contextmanager
    def immediate_tx(self) -> Iterator[sqlite3.Connection]:
        """Execute statements inside a SQLite BEGIN IMMEDIATE write transaction."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def read_session(self) -> Iterator[sqlite3.Connection]:
        """Open a read-only snapshot connection."""
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def inspect_wal_info(self) -> WalSchemaInfo:
        """Return live SQLite journal and synchronous settings."""
        with self.read_session() as conn:
            j_row = conn.execute("PRAGMA journal_mode;").fetchone()
            s_row = conn.execute("PRAGMA synchronous;").fetchone()
            journal = str(j_row[0]) if j_row else "unknown"
            sync_val = str(s_row[0]) if s_row else "unknown"
        return WalSchemaInfo(
            db_path=str(self.db_path),
            journal_mode=journal,
            synchronous_mode=sync_val,
            schema_version=self.SCHEMA_VERSION,
        )
