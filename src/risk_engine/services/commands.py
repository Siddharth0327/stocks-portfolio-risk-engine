"""Every user-initiated change goes through here: validated, versioned, audited.

The UI and the CLI call these functions and nothing else; neither touches tables
directly. Each command opens one short transaction and records an audit event
inside it, so the change and its record can never disagree.
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from ..domain.errors import StaleVersion, ValidationFailed
from ..domain.settings import Settings
from ..domain.types import REFERENCE_SOURCE, OutcomeState, Severity
from ..pipeline import queue
from ..pipeline.calendar import load_calendar
from ..pipeline.compute import PortfolioComputation, compute_portfolio, effective_calendar
from ..sources.bhavcopy import parse_bytes
from ..storage import DataDir, DatasetStore, RawStore, audit, repo, tx, utcnow

MAX_HOLDINGS = 2000
MAX_IMPORT_BYTES = 50 * 1024 * 1024


# ---- holdings ---------------------------------------------------------------
def validate_holdings(holdings: dict[str, int]) -> dict[str, int]:
    if not holdings:
        raise ValidationFailed("a portfolio needs at least one holding")
    if len(holdings) > MAX_HOLDINGS:
        raise ValidationFailed(f"at most {MAX_HOLDINGS} holdings")
    clean: dict[str, int] = {}
    for sym, qty in holdings.items():
        s = repo.normalize_symbol(sym)
        if s in clean:
            raise ValidationFailed(f"duplicate symbol {s}")
        if isinstance(qty, bool) or int(qty) != qty or int(qty) <= 0:
            raise ValidationFailed(f"{s}: quantity must be a positive whole number (long-only), got {qty!r}")
        clean[s] = int(qty)
    return clean


def create_portfolio(conn: sqlite3.Connection, name: str, holdings: dict[str, int], actor: str = "user") -> int:
    name = name.strip()
    if not name or len(name) > 80:
        raise ValidationFailed("portfolio name must be 1-80 characters")
    clean = validate_holdings(holdings)
    with tx(conn):
        if conn.execute("SELECT 1 FROM portfolios WHERE name=?", (name,)).fetchone():
            raise ValidationFailed(f"a portfolio named {name!r} already exists")
        cur = conn.execute("INSERT INTO portfolios(name, holdings_version) VALUES (?, 1)", (name,))
        pid = int(cur.lastrowid)
        for sym, qty in clean.items():
            conn.execute("INSERT INTO holdings VALUES (?,?,?,?)", (pid, 1, repo.ensure_instrument(conn, sym), qty))
        audit(conn, actor, "portfolio_created", str(pid), {"name": name, "holdings": clean})
    return pid


def set_holdings(conn: sqlite3.Connection, portfolio_id: int, holdings: dict[str, int], expected_version: int,
                 actor: str = "user") -> int:
    """New immutable holdings version. `expected_version` is the one the user was looking at."""
    clean = validate_holdings(holdings)
    with tx(conn):
        row = conn.execute("SELECT holdings_version FROM portfolios WHERE portfolio_id=?", (portfolio_id,)).fetchone()
        if row is None:
            raise ValidationFailed(f"unknown portfolio {portfolio_id}")
        if int(row["holdings_version"]) != expected_version:
            raise StaleVersion(f"holdings are at version {row['holdings_version']}, you edited {expected_version}")
        new = expected_version + 1
        for sym, qty in clean.items():
            conn.execute("INSERT INTO holdings VALUES (?,?,?,?)", (portfolio_id, new, repo.ensure_instrument(conn, sym), qty))
        conn.execute("UPDATE portfolios SET holdings_version=? WHERE portfolio_id=?", (new, portfolio_id))
        # outstanding approvals built on the old holdings can no longer be approved
        conn.execute("UPDATE portfolio_outcomes SET state='superseded' WHERE portfolio_id=? AND state IN "
                     "('passed','awaiting_review','blocked') AND holdings_version<>?", (portfolio_id, new))
        audit(conn, actor, "holdings_changed", str(portfolio_id), {"version": new, "holdings": clean})
    return new


def set_auto_publish(conn: sqlite3.Connection, portfolio_id: int, auto: bool, actor: str = "user") -> None:
    with tx(conn):
        conn.execute("UPDATE portfolios SET auto_publish=? WHERE portfolio_id=?", (int(auto), portfolio_id))
        audit(conn, actor, "auto_publish_set", str(portfolio_id), {"auto_publish": auto})


# ---- settings ----------------------------------------------------------------
def update_settings(conn: sqlite3.Connection, changes: dict, expected_version: int, actor: str = "user") -> int:
    with tx(conn):
        version, current = repo.get_settings(conn)
        try:
            new = Settings(**{**current.model_dump(), **changes})
        except Exception as err:
            raise ValidationFailed(str(err)) from err
        nv = repo.put_settings(conn, new, expected_version)
        audit(conn, actor, "settings_changed", str(nv), {"changes": changes, "from": version})
    return nv


def back_up_now(conn: sqlite3.Connection, data_dir: DataDir, actor: str = "user") -> dict:
    """Write a consistent backup into <data dir>/backups, the same as `risk-backup create`. Safe while the worker runs."""
    # the backup format lives with the CLI that also verifies and restores it
    from ..cli.backup import create_backup
    from ..storage.fsutil import read_json

    out = create_backup(data_dir)
    meta = read_json(out / "MANIFEST.json")
    info = {"name": out.name, "files": len(meta["files"]),
            "bytes": sum(f["bytes"] for f in meta["files"].values()),
            "accepted_data_version": meta["accepted_data_version"]}
    with tx(conn):
        audit(conn, actor, "backup_created", out.name, info)
    return info


# ---- runs ------------------------------------------------------------------------
def _local_today(settings: Settings, now: datetime | None) -> str:
    return (now or datetime.now(UTC)).astimezone(ZoneInfo(settings.timezone)).date().isoformat()


def trigger_run(conn: sqlite3.Connection, data_dir: DataDir, mode: str = "normal", actor: str = "user",
                as_of: str | None = None, now: datetime | None = None) -> tuple[str, bool]:
    if mode not in ("normal", "preview"):
        raise ValidationFailed("mode must be normal or preview")
    _, settings = repo.get_settings(conn)
    cal = load_calendar(data_dir.config, repo.calendar_overrides(conn))
    target = as_of or cal.last_session_on_or_before(_local_today(settings, now))
    return queue.enqueue(conn, "manual", target, mode, actor)


def cancel_run(conn: sqlite3.Connection, run_id: str, actor: str = "user") -> str:
    with tx(conn):
        row = conn.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValidationFailed(f"unknown run {run_id}")
        if row["state"] == "queued":
            conn.execute("UPDATE runs SET state='cancelled', finished_at=?, error_code='cancelled' WHERE run_id=?",
                         (utcnow(), run_id))
            result = "cancelled"
        elif row["state"] == "running":
            conn.execute("UPDATE runs SET cancel_requested=1 WHERE run_id=?", (run_id,))
            result = "cancel_requested"
        else:
            raise ValidationFailed(f"run is already {row['state']}")
        audit(conn, actor, "run_cancel", run_id, {"result": result})
    return result


# ---- decisions -----------------------------------------------------------------------
def decide_finding(conn: sqlite3.Connection, fingerprint: str, decision: str, reason: str, actor: str = "user"
                   ) -> int:
    """Accept or reject a HOLD finding. BLOCK findings cannot be decided by anyone."""
    if decision not in ("accept", "reject"):
        raise ValidationFailed("decision must be accept or reject")
    if not reason.strip():
        raise ValidationFailed("a reason is required")
    with tx(conn):
        row = conn.execute("SELECT severity, rule FROM quality_findings WHERE fingerprint=? ORDER BY finding_id DESC LIMIT 1",
                           (fingerprint,)).fetchone()
        if row is None:
            raise ValidationFailed("unknown finding")
        if row["severity"] == Severity.BLOCK.name:
            raise ValidationFailed("this finding blocks publication and cannot be accepted or rejected")
        if row["severity"] != Severity.HOLD.name:
            raise ValidationFailed("only HOLD findings need a decision")
        cur = conn.execute("INSERT INTO finding_decisions(fingerprint, decision, reason, actor, decided_at) VALUES (?,?,?,?,?)",
                           (fingerprint, decision, reason.strip(), actor, utcnow()))
        audit(conn, actor, f"finding_{decision}", fingerprint, {"rule": row["rule"], "reason": reason.strip()})
    return int(cur.lastrowid)


def confirm_market_closed(conn: sqlite3.Connection, trade_date: str, reason: str, actor: str = "user") -> None:
    """The user confirms no stock traded on this weekday (holiday). Stored as a calendar override."""
    if not reason.strip():
        raise ValidationFailed("a reason is required")
    with tx(conn):
        conn.execute("INSERT OR REPLACE INTO calendar_overrides VALUES (?,?,?,?)", (trade_date, 0, reason.strip(), utcnow()))
        audit(conn, actor, "market_closed_confirmed", trade_date, {"reason": reason.strip()})


# ---- publication -----------------------------------------------------------------------
def approve_publication(conn: sqlite3.Connection, portfolio_id: int, run_id: str, actor: str = "user") -> int:
    with tx(conn):
        out = conn.execute("SELECT o.state, o.holdings_version, p.holdings_version cur FROM portfolio_outcomes o "
                           "JOIN portfolios p USING(portfolio_id) WHERE o.run_id=? AND o.portfolio_id=?",
                           (run_id, portfolio_id)).fetchone()
        if out is None or out["state"] != OutcomeState.PASSED:
            raise ValidationFailed("nothing to approve: this result is not waiting for approval")
        if int(out["holdings_version"]) != int(out["cur"]):
            raise StaleVersion("holdings changed after this result was computed; run again")
        newer = conn.execute("SELECT 1 FROM publications p JOIN runs r ON r.run_id=p.run_id WHERE p.portfolio_id=? AND "
                             "r.as_of_date > (SELECT as_of_date FROM runs WHERE run_id=?)", (portfolio_id, run_id)).fetchone()
        if newer:
            raise StaleVersion("a more recent result is already published")
        cur = conn.execute("INSERT INTO publications(portfolio_id, run_id, action, published_at, actor) VALUES (?,?,?,?,?)",
                           (portfolio_id, run_id, "approved", utcnow(), actor))
        conn.execute("INSERT INTO current_publication VALUES (?,?) ON CONFLICT(portfolio_id) DO UPDATE SET "
                     "publication_id=excluded.publication_id", (portfolio_id, cur.lastrowid))
        conn.execute("UPDATE portfolio_outcomes SET state='published' WHERE run_id=? AND portfolio_id=?", (run_id, portfolio_id))
        audit(conn, actor, "publication_approved", f"{portfolio_id}:{run_id}", {})
    return int(cur.lastrowid)


def reject_result(conn: sqlite3.Connection, portfolio_id: int, run_id: str, reason: str, actor: str = "user") -> None:
    with tx(conn):
        n = conn.execute("UPDATE portfolio_outcomes SET state='rejected' WHERE run_id=? AND portfolio_id=? AND state='passed'",
                         (run_id, portfolio_id)).rowcount
        if n == 0:
            raise ValidationFailed("this result is not waiting for approval")
        audit(conn, actor, "publication_rejected", f"{portfolio_id}:{run_id}", {"reason": reason})


def rollback(conn: sqlite3.Connection, portfolio_id: int, publication_id: int, note: str, actor: str = "user") -> int:
    """Re-point the portfolio at an earlier publication. History is kept; nothing is deleted."""
    with tx(conn):
        target = conn.execute("SELECT * FROM publications WHERE publication_id=? AND portfolio_id=?",
                              (publication_id, portfolio_id)).fetchone()
        if target is None:
            raise ValidationFailed("that publication does not belong to this portfolio")
        cur = conn.execute("INSERT INTO publications(portfolio_id, run_id, action, published_at, actor, note) VALUES (?,?,?,?,?,?)",
                           (portfolio_id, target["run_id"], "rollback", utcnow(), actor, note or f"rollback to #{publication_id}"))
        conn.execute("UPDATE current_publication SET publication_id=? WHERE portfolio_id=?", (cur.lastrowid, portfolio_id))
        audit(conn, actor, "publication_rollback", str(portfolio_id), {"to": publication_id})
    return int(cur.lastrowid)


# ---- reference data ----------------------------------------------------------------------
def import_bhavcopy(conn: sqlite3.Connection, data_dir: DataDir, filename: str, payload: bytes, actor: str = "user"
                    ) -> dict:
    """Validate a downloaded NSE bhavcopy file, keep the original bytes as evidence, register it."""
    if len(payload) > MAX_IMPORT_BYTES:
        raise ValidationFailed("file is larger than 50 MB")
    try:
        parsed = parse_bytes(payload)
    except Exception as err:
        raise ValidationFailed(f"not a valid bhavcopy file: {err}") from err
    trade_date = parsed.flags["trade_date"]
    from ..storage.fsutil import sha256_bytes
    same = conn.execute("SELECT fetch_id FROM raw_artifacts WHERE source=? AND checksum=?",
                        (REFERENCE_SOURCE, sha256_bytes(payload))).fetchone()
    if same:  # identical bytes already imported: keep the original evidence, add nothing
        return {"fetch_id": same["fetch_id"], "trade_date": trade_date, "rows": parsed.flags["rows"], "duplicate": True}
    artifact = RawStore(data_dir).save(REFERENCE_SOURCE, payload, {"imported_by": actor, "filename": filename[:200],
                                                                    "trade_date": trade_date, "layout": parsed.flags["layout"]})
    with tx(conn):
        conn.execute("INSERT OR IGNORE INTO raw_artifacts VALUES (?,?,?,?,?,?)", (artifact.fetch_id, REFERENCE_SOURCE, trade_date,
                                                                                 artifact.meta["checksum"], actor, utcnow()))
        audit(conn, actor, "bhavcopy_imported", artifact.fetch_id, {"trade_date": trade_date, "rows": parsed.flags["rows"]})
    return {"fetch_id": artifact.fetch_id, "trade_date": trade_date, "rows": parsed.flags["rows"], "duplicate": False}


# ---- what-if ------------------------------------------------------------------------------
def what_if(conn: sqlite3.Connection, data_dir: DataDir, holdings: dict[str, int]) -> tuple[PortfolioComputation, str | None]:
    """Risk of hypothetical holdings from the accepted data version. Writes nothing."""
    clean = validate_holdings(holdings)
    version = repo.accepted_version(conn)
    if version is None:
        raise ValidationFailed("no accepted data yet; run the pipeline first")
    sym_ids = {r["canonical_symbol"]: int(r["instrument_id"]) for r in conn.execute("SELECT instrument_id, canonical_symbol FROM instruments")}
    unknown = [s for s in clean if s not in sym_ids]
    if unknown:
        raise ValidationFailed(f"no data for {unknown}; add them to a portfolio or the watchlist first")
    pairs = [(sym_ids[s], q) for s, q in clean.items()]
    store = DatasetStore(data_dir)
    manifest = store.load_manifest(version)
    ph = ",".join("?" for _ in pairs)
    prices = store.read(manifest, "prices", ["instrument_id", "trade_date", "close_source", "close_adj"],
                        f"source = 'yahoo' AND instrument_id IN ({ph})", [i for i, _ in pairs])
    if prices.empty:
        raise ValidationFailed("no prices for those symbols in the accepted data")
    sv, settings = repo.get_settings(conn)
    as_of = str(prices["trade_date"].max())
    auto = [r["trade_date"] for r in conn.execute("SELECT trade_date FROM calendar_overrides WHERE is_session=0")]
    cal = effective_calendar(load_calendar(data_dir.config, repo.calendar_overrides(conn)), auto)
    return compute_portfolio(prices, pairs, as_of, settings, cal, backtests=False), version
