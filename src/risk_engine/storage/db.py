"""SQLite control database: WAL, foreign keys, busy timeout, short transactions,
numbered migrations tracked with PRAGMA user_version (backup before migrating)."""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

BUSY_TIMEOUT_MS = 10_000


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    uri = f"file:{path}?mode={'ro' if readonly else 'rwc'}"
    conn = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys=ON")
    if not readonly:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    """Short write transaction. BEGIN IMMEDIATE when claiming a run or publishing."""
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _migrations() -> list[tuple[int, str, str]]:
    out = []
    pkg = resources.files("risk_engine.storage") / "migrations"
    for entry in pkg.iterdir():
        m = re.match(r"^(\d{3})_.*\.sql$", entry.name)
        if m:
            out.append((int(m.group(1)), entry.name, entry.read_text()))
    return sorted(out)


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def backup_db(conn: sqlite3.Connection, dest: Path) -> None:
    """SQLite online backup API (consistent even while other connections write)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    out = sqlite3.connect(dest)
    try:
        conn.backup(out)
    finally:
        out.close()


def migrate(conn: sqlite3.Connection, backup_dir: Path | None = None) -> int:
    current = schema_version(conn)
    pending = [m for m in _migrations() if m[0] > current]
    if pending and current > 0 and backup_dir is not None:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup_db(conn, backup_dir / f"control-pre-migration-v{current}-{stamp}.db")
    for number, _name, sql in pending:
        try:
            conn.executescript(f"BEGIN IMMEDIATE;\n{sql}\nPRAGMA user_version={number};\nCOMMIT;")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return schema_version(conn)


def open_db(path: Path, backup_dir: Path | None = None) -> sqlite3.Connection:
    conn = connect(path)
    migrate(conn, backup_dir)
    return conn


def audit(conn: sqlite3.Connection, actor: str, action: str, subject: str | None = None,
          detail: dict | None = None) -> None:
    """Append an audit event. Call inside the same transaction as the change."""
    import json

    conn.execute(
        "INSERT INTO audit_events(ts, actor, action, subject, detail_json) VALUES (?,?,?,?,?)",
        (utcnow(), actor, action, subject, json.dumps(detail or {}, sort_keys=True, default=str)),
    )
