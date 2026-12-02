"""SQLite connection and numbered-migration runner (PRAGMA user_version)."""
import re
import shutil
import sqlite3
from importlib import resources
from pathlib import Path

BUSY_TIMEOUT_MS = 5000
_MIGRATION = re.compile(r"^(\d{4})_.+\.sql$")


def connect(path: Path | str) -> sqlite3.Connection:
    """Autocommit connection; callers open explicit transactions (BEGIN IMMEDIATE)."""
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    return conn


def _migrations() -> list[tuple[int, str, str]]:
    found = []
    for entry in resources.files("risk_engine.storage").joinpath("migrations").iterdir():
        m = _MIGRATION.match(entry.name)
        if m:
            found.append((int(m.group(1)), entry.name, entry.read_text()))
    found.sort()
    versions = [v for v, _, _ in found]
    if versions != list(range(1, len(versions) + 1)):
        raise RuntimeError(f"migration numbers must be contiguous from 1: {versions}")
    return found


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection, db_path: Path | str | None = None) -> int:
    """Apply pending migrations, each atomically. Back up the file first if it has content."""
    current = schema_version(conn)
    pending = [m for m in _migrations() if m[0] > current]
    if current > 0 and pending and db_path is not None:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        shutil.copy2(db_path, f"{db_path}.pre-migration-{current}")
    for version, _name, sql in pending:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in _split(sql):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version={version}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return schema_version(conn)


def _split(sql: str) -> list[str]:
    out, buf = [], ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


def open_control_db(path: Path | str) -> sqlite3.Connection:
    conn = connect(path)
    migrate(conn, path)
    return conn
