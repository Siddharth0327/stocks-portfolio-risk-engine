"""Read-only views the UI renders. No writes, no pipeline imports beyond file layout."""
from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from ..storage import DataDir, repo
from ..storage.fsutil import read_json


def _rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


def portfolios(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for p in repo.list_portfolios(conn):
        pid = int(p["portfolio_id"])
        pub = repo.current_publication(conn, pid)
        latest = conn.execute("SELECT o.state, o.run_id, o.detail_json, r.as_of_date FROM portfolio_outcomes o JOIN runs r USING(run_id) "
                              "WHERE o.portfolio_id=? ORDER BY r.created_at DESC LIMIT 1", (pid,)).fetchone()
        out.append({"portfolio_id": pid, "name": p["name"], "holdings_version": int(p["holdings_version"]),
                    "auto_publish": bool(p["auto_publish"]),
                    "holdings": [(h.symbol, h.quantity) for h in repo.current_holdings(conn, pid)],
                    "published_run": pub["run_id"] if pub else None,
                    "publication_id": int(pub["publication_id"]) if pub else None,
                    "latest_state": latest["state"] if latest else None,
                    "latest_run": latest["run_id"] if latest else None,
                    "latest_reasons": json.loads(latest["detail_json"] or "{}").get("reasons", []) if latest else []})
    return out


def published_result(conn: sqlite3.Connection, data_dir: DataDir, portfolio_id: int) -> dict | None:
    pub = repo.current_publication(conn, portfolio_id)
    if pub is None:
        return None
    path = data_dir.results / pub["run_id"] / f"portfolio={portfolio_id}.json"
    if not path.exists():
        return None
    body = read_json(path)
    body["publication"] = {k: pub[k] for k in pub.keys()}
    return body


def result_for_run(data_dir: DataDir, run_id: str, portfolio_id: int) -> dict | None:
    path = data_dir.results / run_id / f"portfolio={portfolio_id}.json"
    return read_json(path) if path.exists() else None


def runs(conn: sqlite3.Connection, limit: int = 30) -> list[dict]:
    return _rows(conn.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)))


def run_steps(conn: sqlite3.Connection, run_id: str) -> list[dict]:
    return _rows(conn.execute("SELECT step, attempt, state, reused, error_code, started_at, ended_at FROM run_steps "
                              "WHERE run_id=? ORDER BY started_at, step", (run_id,)))


def review_queue(conn: sqlite3.Connection) -> list[dict]:
    """Findings from each portfolio's latest run that still need a person (HOLD, undecided)."""
    decisions = repo.latest_decisions(conn)
    last = conn.execute("SELECT run_id FROM runs WHERE state='completed' AND mode='normal' ORDER BY created_at DESC LIMIT 1").fetchone()
    if last is None:
        return []
    out = []
    for r in conn.execute("SELECT f.*, i.canonical_symbol FROM quality_findings f LEFT JOIN instruments i USING(instrument_id) "
                          "WHERE f.run_id=? AND f.severity IN ('HOLD','BLOCK') ORDER BY f.severity DESC, f.trade_date", (last["run_id"],)):
        d = dict(r)
        d["detail"] = json.loads(d.pop("detail_json") or "{}")
        dec = decisions.get(d["fingerprint"])
        d["decision"] = dec["decision"] if dec else None
        d["decision_reason"] = dec["reason"] if dec else None
        out.append(d)
    return out


def awaiting_approval(conn: sqlite3.Connection) -> list[dict]:
    return _rows(conn.execute("SELECT o.run_id, o.portfolio_id, p.name, r.as_of_date FROM portfolio_outcomes o "
                              "JOIN portfolios p USING(portfolio_id) JOIN runs r USING(run_id) WHERE o.state='passed' "
                              "ORDER BY r.as_of_date DESC"))


def publications(conn: sqlite3.Connection, portfolio_id: int, limit: int = 30) -> list[dict]:
    return _rows(conn.execute("SELECT p.*, r.as_of_date FROM publications p JOIN runs r USING(run_id) "
                              "WHERE p.portfolio_id=? ORDER BY p.publication_id DESC LIMIT ?", (portfolio_id, limit)))


def audit_events(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    return _rows(conn.execute("SELECT * FROM audit_events ORDER BY event_id DESC LIMIT ?", (limit,)))


def comparisons(conn: sqlite3.Connection, data_dir: DataDir, limit: int = 200):
    from ..storage import DatasetStore
    version = repo.accepted_version(conn)
    if version is None:
        return None
    store = DatasetStore(data_dir)
    df = store.read(store.load_manifest(version), "source_comparisons")
    return df.sort_values("trade_date", ascending=False).head(limit) if len(df) else df


def health(conn: sqlite3.Connection, data_dir: DataDir, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    last_ok = conn.execute("SELECT run_id, as_of_date, finished_at FROM runs WHERE state='completed' AND mode='normal' "
                           "ORDER BY finished_at DESC LIMIT 1").fetchone()
    last_fail = conn.execute("SELECT run_id, error_code, error_message, finished_at FROM runs WHERE state='failed' "
                             "ORDER BY finished_at DESC LIMIT 1").fetchone()
    running = conn.execute("SELECT run_id, heartbeat_at FROM runs WHERE state='running'").fetchone()
    queued = conn.execute("SELECT COUNT(*) FROM runs WHERE state='queued'").fetchone()[0]
    lock_free = True
    try:
        import fcntl
        with open(data_dir.lock_file, "a+") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh, fcntl.LOCK_UN)
            except OSError:
                lock_free = False
    except OSError:
        pass
    return {"last_success": dict(last_ok) if last_ok else None, "last_failure": dict(last_fail) if last_fail else None,
            "running": dict(running) if running else None, "queued": int(queued),
            "worker_alive": not lock_free, "accepted_data_version": repo.accepted_version(conn),
            "settings_version": repo.get_settings(conn)[0]}


def instrument_symbols(conn: sqlite3.Connection) -> dict[int, str]:
    """instrument_id -> canonical symbol, for labelling result weights."""
    return {int(r["instrument_id"]): r["canonical_symbol"]
            for r in conn.execute("SELECT instrument_id, canonical_symbol FROM instruments")}


def active_run(conn: sqlite3.Connection) -> dict | None:
    """The running run, else the oldest queued one."""
    row = conn.execute("SELECT * FROM runs WHERE state IN ('running','queued') "
                       "ORDER BY state='running' DESC, created_at LIMIT 1").fetchone()
    return dict(row) if row else None


def settings(conn: sqlite3.Connection) -> tuple[int, dict]:
    version, s = repo.get_settings(conn)
    return version, s.model_dump()
