import sqlite3

import pytest

from risk_engine.storage.sqlite import connect, migrate, open_control_db, schema_version

TABLES = {"instruments", "symbol_map", "trading_calendar", "portfolios", "holdings",
          "settings_versions", "runs", "run_steps", "portfolio_outcomes", "quality_findings",
          "finding_decisions", "publications", "current_publication", "audit_log"}


def test_migrate_creates_schema_and_is_idempotent(tmp_path):
    db = tmp_path / "c.db"
    conn = open_control_db(db)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names
    v = schema_version(conn)
    assert v >= 1
    assert migrate(conn, db) == v


def test_pragmas(tmp_path):
    conn = connect(tmp_path / "c.db")
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL


def test_constraints(tmp_path):
    conn = open_control_db(tmp_path / "c.db")
    conn.execute("INSERT INTO instruments(instrument_id, exchange) VALUES (1,'NSE')")
    conn.execute("INSERT INTO portfolios(name, holdings_version) VALUES ('p',1)")
    with pytest.raises(sqlite3.IntegrityError):  # quantity must be positive
        conn.execute("INSERT INTO holdings VALUES (1,1,1,0)")
    with pytest.raises(sqlite3.IntegrityError):  # unknown instrument
        conn.execute("INSERT INTO holdings VALUES (1,1,99,5)")
    with pytest.raises(sqlite3.IntegrityError):  # bad outcome state
        conn.execute("INSERT INTO portfolio_outcomes VALUES ('x',1,1,'nope')")
