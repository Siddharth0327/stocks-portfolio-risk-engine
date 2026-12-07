"""Run queue, single-worker lock, crash recovery and the schedule with catch-up.

Concurrency rules (all enforced by the database, not by hope):
  * at most one `running` run          -> unique partial index one_running
  * at most one `queued` run per key   -> unique partial index one_queued; duplicates coalesce
  * one worker process at a time       -> exclusive flock on worker.lock
"""
from __future__ import annotations

import fcntl
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Iterator
from zoneinfo import ZoneInfo

from ..domain.types import RunState
from ..storage import audit, repo, tx, utcnow
from ..storage.paths import DataDir
from .calendar import load_calendar

MAX_SCHEDULED_ATTEMPTS = 6
RETRY_GAP_SECONDS = 30 * 60


class WorkerAlreadyRunning(RuntimeError):
    pass


@contextmanager
def worker_lock(data_dir: DataDir) -> Iterator[None]:
    fh = open(data_dir.lock_file, "a+")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as err:
            raise WorkerAlreadyRunning("another worker holds the lock") from err
        yield
    finally:
        fh.close()  # closing releases the flock, including after a crash


def enqueue(conn: sqlite3.Connection, trigger: str, as_of: str, mode: str = "normal",
            requested_by: str = "system", dedupe_key: str | None = None, parent: str | None = None
            ) -> tuple[str, bool]:
    """Returns (run_id, created). A duplicate queued request returns the existing run (coalesced)."""
    key = dedupe_key or f"{trigger}:{mode}:{as_of}"
    with tx(conn):
        existing = conn.execute("SELECT run_id FROM runs WHERE dedupe_key=? AND state='queued'", (key,)).fetchone()
        if existing:
            return existing["run_id"], False
        run_id = f"run-{datetime.now(UTC):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
        conn.execute(
            "INSERT INTO runs(run_id, trigger, mode, state, dedupe_key, as_of_date, created_at, requested_by, parent_run_id)"
            " VALUES (?,?,?,?,?,?,?,?,?)", (run_id, trigger, mode, RunState.QUEUED, key, as_of, utcnow(), requested_by, parent))
        audit(conn, requested_by, "run_enqueued", run_id, {"trigger": trigger, "mode": mode, "as_of": as_of})
    return run_id, True


def claim_next(conn: sqlite3.Connection, code_commit: str = "unknown") -> str | None:
    with tx(conn):
        if conn.execute("SELECT 1 FROM runs WHERE state='running'").fetchone():
            return None
        row = conn.execute("SELECT run_id FROM runs WHERE state='queued' ORDER BY created_at, run_id LIMIT 1").fetchone()
        if row is None:
            return None
        sv, _ = repo.get_settings(conn)
        conn.execute("UPDATE runs SET state='running', started_at=?, heartbeat_at=?, settings_version=?, code_commit=? "
                     "WHERE run_id=?", (utcnow(), utcnow(), sv, code_commit, row["run_id"]))
        return row["run_id"]


def recover_stale(conn: sqlite3.Connection) -> list[str]:
    """Only call while holding the worker lock: any 'running' row then belongs to a dead worker.

    The dead run is marked failed (never silently resumed) and a retry is queued
    that reuses its fetched raw data through the step cache.
    """
    out = []
    for r in conn.execute("SELECT run_id, trigger, mode, as_of_date FROM runs WHERE state='running'").fetchall():
        with tx(conn):
            conn.execute("UPDATE runs SET state='failed', finished_at=?, error_code='worker_crashed', "
                         "error_message='worker stopped while this run was in progress' WHERE run_id=?",
                         (utcnow(), r["run_id"]))
            audit(conn, "system", "run_recovered", r["run_id"], {})
        if r["trigger"] != "retry":
            rid, _ = enqueue(conn, "retry", r["as_of_date"], r["mode"], "system", parent=r["run_id"],
                             dedupe_key=f"retry:{r['mode']}:{r['as_of_date']}")
            out.append(rid)
    return out


def due_scheduled(conn: sqlite3.Connection, data_dir: DataDir, now: datetime) -> str | None:
    """The as-of date a scheduled run should target now, or None. Provides catch-up after downtime."""
    _, settings = repo.get_settings(conn)
    if settings.schedule_paused:
        return None
    local = now.astimezone(ZoneInfo(settings.timezone))
    hh, mm = (int(x) for x in settings.schedule_time.split(":"))
    cal = load_calendar(data_dir.config, repo.calendar_overrides(conn))
    today = local.date().isoformat()
    # before the schedule time today, the newest eligible data date is the previous session
    if (local.hour, local.minute) < (hh, mm):
        target = cal.previous_session(today) if cal.is_session(today) else cal.last_session_on_or_before(today)
    else:
        target = cal.last_session_on_or_before(today)
    if not repo.list_portfolios(conn):
        return None
    # a run for this session or a later one (e.g. a manual "run now") that is queued, running or done means
    # nothing is due: catching up an older session after a newer one would only be superseded
    done = conn.execute("SELECT 1 FROM runs WHERE mode='normal' AND as_of_date>=? AND state IN ('queued','running',"
                        "'completed')", (target,)).fetchone()
    if done:
        return None
    fails = conn.execute("SELECT COUNT(*) c, MAX(finished_at) last FROM runs WHERE as_of_date=? AND mode='normal' "
                         "AND state='failed'", (target,)).fetchone()
    if fails["c"] >= MAX_SCHEDULED_ATTEMPTS:
        return None
    if fails["last"]:
        last = datetime.strptime(fails["last"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=ZoneInfo("UTC"))
        if (now - last).total_seconds() < RETRY_GAP_SECONDS:
            return None
    return target
