"""Shared control-database queries used by both services and the pipeline.

Plain functions over a sqlite3 connection; they never open transactions
themselves (callers decide) except where noted.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

from ..domain.errors import StaleVersion, ValidationFailed
from ..domain.settings import Settings
from ..domain.types import PRIMARY_SOURCE, REFERENCE_SOURCE, Holding
from .db import utcnow

_SYMBOL = re.compile(r"^[A-Z0-9&-]{1,20}$")
FAR_PAST = "1900-01-01"


# ---- settings ------------------------------------------------------------
def get_settings(conn: sqlite3.Connection) -> tuple[int, Settings]:
    row = conn.execute("SELECT version, body_json FROM settings_versions ORDER BY version DESC LIMIT 1").fetchone()
    if row is None:
        return 0, Settings()
    return int(row["version"]), Settings(**json.loads(row["body_json"]))


def put_settings(conn: sqlite3.Connection, settings: Settings, expected_version: int) -> int:
    """Insert a new immutable settings version. Caller holds the transaction."""
    current, _ = get_settings(conn)
    if current != expected_version:
        raise StaleVersion(f"settings are at version {current}, you edited version {expected_version}")
    new = current + 1
    conn.execute("INSERT INTO settings_versions(version, body_json, created_at) VALUES (?,?,?)",
                 (new, settings.model_dump_json(), utcnow()))
    return new


# ---- instruments ---------------------------------------------------------
def normalize_symbol(symbol: str) -> str:
    s = symbol.strip().upper()
    if s.endswith(".NS"):
        s = s[:-3]
    if not _SYMBOL.match(s):
        raise ValidationFailed(f"invalid NSE symbol: {symbol!r}")
    return s


def ensure_instrument(conn: sqlite3.Connection, symbol: str) -> int:
    """Find or create the instrument and its default source symbol maps. Caller holds the transaction."""
    from ..sources.bhavcopy import bhavcopy_symbol
    from ..sources.yahoo import yahoo_symbol

    canon = normalize_symbol(symbol)
    row = conn.execute("SELECT instrument_id FROM instruments WHERE canonical_symbol=?", (canon,)).fetchone()
    if row:
        return int(row["instrument_id"])
    cur = conn.execute("INSERT INTO instruments(canonical_symbol, exchange) VALUES (?, 'NSE')", (canon,))
    iid = int(cur.lastrowid)
    for source, sym in ((PRIMARY_SOURCE, yahoo_symbol(canon)), (REFERENCE_SOURCE, bhavcopy_symbol(canon))):
        conn.execute("INSERT INTO symbol_map(instrument_id, source, symbol, valid_from) VALUES (?,?,?,?)",
                     (iid, source, sym, FAR_PAST))
    return iid


@dataclass(frozen=True)
class Tracked:
    instrument_id: int
    canonical: str
    yahoo: str
    bhav: str
    isin: str | None


def instrument_info(conn: sqlite3.Connection, ids: list[int] | None = None) -> dict[int, Tracked]:
    rows = conn.execute("SELECT instrument_id, canonical_symbol, isin FROM instruments").fetchall()
    maps = conn.execute("SELECT instrument_id, source, symbol FROM symbol_map WHERE valid_to IS NULL").fetchall()
    by: dict[int, dict[str, str]] = {}
    for m in maps:
        by.setdefault(int(m["instrument_id"]), {})[m["source"]] = m["symbol"]
    out = {}
    for r in rows:
        iid = int(r["instrument_id"])
        if ids is not None and iid not in ids:
            continue
        out[iid] = Tracked(iid, r["canonical_symbol"], by.get(iid, {}).get(PRIMARY_SOURCE, ""),
                           by.get(iid, {}).get(REFERENCE_SOURCE, ""), r["isin"])
    return out


def symbol_resolver(conn: sqlite3.Connection):
    """(source, symbol, date) -> instrument_id, honouring valid_from/valid_to."""
    rows = conn.execute("SELECT instrument_id, source, symbol, valid_from, valid_to FROM symbol_map").fetchall()
    idx: dict[tuple[str, str], list[tuple[str, str | None, int]]] = {}
    for r in rows:
        idx.setdefault((r["source"], r["symbol"]), []).append((r["valid_from"], r["valid_to"],
                                                                int(r["instrument_id"])))

    def resolve(source: str, symbol: str, trade_date: str) -> int | None:
        for vf, vt, iid in idx.get((source, symbol), []):
            if vf <= trade_date and (vt is None or trade_date <= vt):
                return iid
        return None

    return resolve


# ---- portfolios and holdings ---------------------------------------------
def list_portfolios(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM portfolios ORDER BY portfolio_id").fetchall()


def current_holdings(conn: sqlite3.Connection, portfolio_id: int, version: int | None = None) -> list[Holding]:
    if version is None:
        row = conn.execute("SELECT holdings_version FROM portfolios WHERE portfolio_id=?", (portfolio_id,)).fetchone()
        if row is None:
            raise ValidationFailed(f"unknown portfolio {portfolio_id}")
        version = int(row["holdings_version"])
    rows = conn.execute(
        "SELECT h.instrument_id, i.canonical_symbol, h.quantity FROM holdings h "
        "JOIN instruments i USING(instrument_id) WHERE h.portfolio_id=? AND h.version=? "
        "ORDER BY i.canonical_symbol", (portfolio_id, version)).fetchall()
    return [Holding(int(r["instrument_id"]), r["canonical_symbol"], int(r["quantity"])) for r in rows]


def holdings_snapshot(conn: sqlite3.Connection) -> dict[int, dict]:
    """{portfolio_id: {version, auto_publish, holdings: [(iid, qty)]}} captured once per run."""
    snap = {}
    for p in list_portfolios(conn):
        pid = int(p["portfolio_id"])
        hs = current_holdings(conn, pid)
        snap[pid] = {"name": p["name"], "version": int(p["holdings_version"]),
                     "holdings": [(h.instrument_id, h.quantity) for h in hs]}
    return snap


# ---- decisions and versions ------------------------------------------------
def latest_decisions(conn: sqlite3.Connection) -> dict[str, dict]:
    rows = conn.execute(
        "SELECT d.* FROM finding_decisions d JOIN (SELECT fingerprint, MAX(decision_id) m "
        "FROM finding_decisions GROUP BY fingerprint) x ON d.decision_id = x.m").fetchall()
    return {r["fingerprint"]: {"decision": r["decision"], "reason": r["reason"], "actor": r["actor"],
                               "decision_id": int(r["decision_id"])} for r in rows}


def max_decision_id(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(decision_id),0) FROM finding_decisions").fetchone()[0])


def accepted_version(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key='accepted_data_version'").fetchone()
    return row["value"] if row and row["value"] else None


def set_accepted_version(conn: sqlite3.Connection, version: str) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES ('accepted_data_version', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (version,))


def calendar_overrides(conn: sqlite3.Connection) -> dict[str, bool]:
    return {r["trade_date"]: bool(r["is_session"])
            for r in conn.execute("SELECT trade_date, is_session FROM calendar_overrides")}


def current_publication(conn: sqlite3.Connection, portfolio_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT p.* FROM current_publication c JOIN publications p USING(publication_id) "
        "WHERE c.portfolio_id=?", (portfolio_id,)).fetchone()
