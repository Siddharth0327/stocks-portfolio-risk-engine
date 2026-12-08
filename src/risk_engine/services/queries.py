"""Read-only views the UI renders. No writes, no pipeline imports beyond file layout."""
from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from ..domain.types import REFERENCE_SOURCE
from ..storage import DataDir, repo
from ..storage.db import schema_version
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


# ---- Settings and health page --------------------------------------------------------
HEARTBEAT_STALE_SECONDS = 120


def _parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _calendar(conn: sqlite3.Connection, data_dir: DataDir):
    from ..pipeline.calendar import load_calendar  # calendar is file layout + overrides; no pipeline state
    return load_calendar(data_dir.config, repo.calendar_overrides(conn))


def schedule_status(conn: sqlite3.Connection, data_dir: DataDir, now: datetime | None = None) -> dict:
    """Schedule as configured, plus the next time the worker will enqueue a scheduled run."""
    from zoneinfo import ZoneInfo

    now = now or datetime.now(UTC)
    _, s = repo.get_settings(conn)
    tz = ZoneInfo(s.timezone)
    hh, mm = (int(x) for x in s.schedule_time.split(":"))
    nxt = None
    if not s.schedule_paused:
        cal = _calendar(conn, data_dir)
        local = now.astimezone(tz)
        day = local.date()
        for _ in range(15):
            at = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
            if at > local and cal.is_session(day.isoformat()):
                nxt = at
                break
            day = day.fromordinal(day.toordinal() + 1)
    return {"time": s.schedule_time, "timezone": s.timezone, "paused": s.schedule_paused,
            "manual_approval": s.manual_approval, "next_run": nxt.isoformat() if nxt else None,
            "has_portfolios": bool(repo.list_portfolios(conn))}


def data_freshness(conn: sqlite3.Connection, data_dir: DataDir, now: datetime | None = None) -> dict:
    """How current the accepted data is: newest price per tracked stock against the latest session."""
    from zoneinfo import ZoneInfo

    from ..storage import DatasetStore

    now = now or datetime.now(UTC)
    _, s = repo.get_settings(conn)
    cal = _calendar(conn, data_dir)
    today = now.astimezone(ZoneInfo(s.timezone)).date().isoformat()
    expected = cal.last_session_on_or_before(today)
    version = repo.accepted_version(conn)
    created = conn.execute("SELECT created_at FROM data_versions WHERE data_version=?", (version,)).fetchone() if version else None
    rows: list[dict] = []
    if version:
        store = DatasetStore(data_dir)
        df = store.read(store.load_manifest(version), "prices", ["instrument_id", "source", "trade_date"])
        if len(df):
            last = df.groupby(["instrument_id", "source"], as_index=False)["trade_date"].max()
            symbols = instrument_symbols(conn)
            for r in last.itertuples(index=False):
                lt = str(r.trade_date)
                behind = len(cal.sessions(lt, expected)) - 1 if lt <= expected else 0
                rows.append({"symbol": symbols.get(int(r.instrument_id), f"#{r.instrument_id}"), "source": r.source,
                             "last_trade_date": lt, "sessions_behind": max(behind, 0)})
            rows.sort(key=lambda x: (-x["sessions_behind"], x["symbol"], x["source"]))
    ref = conn.execute("SELECT MAX(trade_date) d, COUNT(*) n FROM raw_artifacts WHERE source=?",
                       (REFERENCE_SOURCE,)).fetchone()
    return {"expected_session": expected, "accepted_data_version": version,
            "accepted_at": created["created_at"] if created else None,
            "stale_after_sessions": s.stale_price_sessions, "stocks": rows,
            "latest_reference_date": ref["d"], "reference_files": int(ref["n"])}


def recent_imports(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    return _rows(conn.execute("SELECT fetch_id, source, trade_date, imported_by, created_at FROM raw_artifacts "
                              "ORDER BY created_at DESC LIMIT ?",
                              (limit,)))


def settings_history(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    out = []
    for r in conn.execute("SELECT ts, actor, subject, detail_json FROM audit_events WHERE action='settings_changed' "
                          "ORDER BY event_id DESC LIMIT ?", (limit,)):
        detail = json.loads(r["detail_json"] or "{}")
        out.append({"version": int(r["subject"]), "changed_at": r["ts"], "actor": r["actor"],
                    "changes": detail.get("changes", {})})
    return out


def backups(data_dir: DataDir) -> list[dict]:
    """Backups under <data dir>/backups, newest first, read from each MANIFEST.json (not re-verified)."""
    base = data_dir.backups
    out = []
    if base.exists():
        for b in base.iterdir():
            m = b / "MANIFEST.json"
            if not b.is_dir() or b.name.startswith(".") or not m.exists():
                continue
            try:
                meta = read_json(m)
            except (OSError, ValueError):
                out.append({"name": b.name, "path": str(b), "created_at": None, "files": 0, "bytes": 0,
                            "accepted_data_version": None, "readable": False})
                continue
            files = meta.get("files", {})
            out.append({"name": b.name, "path": str(b), "created_at": meta.get("created_at"), "files": len(files),
                        "bytes": sum(int(f.get("bytes", 0)) for f in files.values()),
                        "accepted_data_version": meta.get("accepted_data_version"), "readable": True})
    out.sort(key=lambda x: x["created_at"] or "", reverse=True)
    return out


def system_health(conn: sqlite3.Connection, data_dir: DataDir, now: datetime | None = None) -> dict:
    """`health()` plus the checks the Settings and health page turns into warnings."""
    now = now or datetime.now(UTC)
    h = health(conn, data_dir, now)
    run = h["running"]
    beat = _parse_ts(run["heartbeat_at"]) if run else None
    h["heartbeat_age_seconds"] = (now - beat).total_seconds() if beat else None
    h["heartbeat_stale"] = bool(run) and (beat is None or h["heartbeat_age_seconds"] > HEARTBEAT_STALE_SECONDS)
    h["recent_failures"] = _rows(conn.execute(
        "SELECT run_id, mode, trigger, as_of_date, error_code, error_message, finished_at FROM runs "
        "WHERE state='failed' ORDER BY finished_at DESC LIMIT 10"))
    bks = backups(data_dir)
    h["last_backup"] = bks[0] if bks else None
    last = _parse_ts(bks[0]["created_at"]) if bks else None
    h["backup_age_days"] = (now - last).total_seconds() / 86400 if last else None
    h["schema_version"] = schema_version(conn)
    return h
