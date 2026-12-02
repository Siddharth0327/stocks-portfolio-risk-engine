"""Run queue: every trigger (schedule, catch-up, Run now) enqueues the same request."""
import sqlite3
import uuid
from contextlib import contextmanager

from risk_engine.domain.types import RunMode, RunState

from . import audit


@contextmanager
def immediate(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def dedupe_key(mode: RunMode, as_of_date: str) -> str:
    return f"{mode.value}:{as_of_date}"


def request_run(conn: sqlite3.Connection, trigger: str, as_of_date: str,
                mode: RunMode = RunMode.NORMAL, actor: str = "system") -> tuple[str, bool]:
    """Queue a run. Returns (run_id, created). A matching queued run is returned, not duplicated."""
    key = dedupe_key(mode, as_of_date)
    with immediate(conn):
        row = conn.execute("SELECT run_id FROM runs WHERE dedupe_key=? AND state='queued'",
                           (key,)).fetchone()
        if row:
            return row["run_id"], False
        run_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO runs(run_id,trigger,mode,state,dedupe_key,as_of_date,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (run_id, trigger, mode.value, RunState.QUEUED.value, key, as_of_date, audit.utcnow()))
        audit.record(conn, actor, "run.requested", run_id,
                     after={"trigger": trigger, "mode": mode.value, "as_of_date": as_of_date})
    return run_id, True


def claim_next_run(conn: sqlite3.Connection, code_commit: str | None = None) -> str | None:
    """Move the oldest queued run to running. None if nothing queued or a run is already running."""
    with immediate(conn):
        if conn.execute("SELECT 1 FROM runs WHERE state='running'").fetchone():
            return None
        row = conn.execute("SELECT run_id FROM runs WHERE state='queued' "
                           "ORDER BY created_at, rowid LIMIT 1").fetchone()
        if not row:
            return None
        now = audit.utcnow()
        conn.execute("UPDATE runs SET state='running', heartbeat_at=?, code_commit=? WHERE run_id=?",
                     (now, code_commit, row["run_id"]))
        audit.record(conn, "worker", "run.started", row["run_id"])
        return row["run_id"]


def heartbeat(conn: sqlite3.Connection, run_id: str) -> None:
    conn.execute("UPDATE runs SET heartbeat_at=? WHERE run_id=? AND state='running'",
                 (audit.utcnow(), run_id))


def request_cancel(conn: sqlite3.Connection, run_id: str, actor: str) -> str:
    """Queued runs cancel at once; running runs stop at the next check. Returns resulting state."""
    with immediate(conn):
        row = conn.execute("SELECT state FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        if row["state"] == "queued":
            conn.execute("UPDATE runs SET state='cancelled' WHERE run_id=?", (run_id,))
            audit.record(conn, actor, "run.cancelled", run_id)
            return "cancelled"
        if row["state"] == "running":
            conn.execute("UPDATE runs SET cancel_requested=1 WHERE run_id=?", (run_id,))
            audit.record(conn, actor, "run.cancel_requested", run_id)
            return "running"
        return row["state"]


def cancel_requested(conn: sqlite3.Connection, run_id: str) -> bool:
    row = conn.execute("SELECT cancel_requested FROM runs WHERE run_id=?", (run_id,)).fetchone()
    return bool(row and row["cancel_requested"])


def finish_run(conn: sqlite3.Connection, run_id: str, state: RunState, error: str | None = None) -> None:
    if state in (RunState.QUEUED, RunState.RUNNING):
        raise ValueError("finish_run needs a terminal state")
    with immediate(conn):
        conn.execute("UPDATE runs SET state=?, error=? WHERE run_id=? AND state='running'",
                     (state.value, error, run_id))
        audit.record(conn, "worker", f"run.{state.value}", run_id, reason=error)


def recover_abandoned(conn: sqlite3.Connection) -> list[str]:
    """Call only while holding the worker lock: any 'running' run belongs to a dead worker.
    Marks it failed ('abandoned') and queues a recovery run for the same date and mode."""
    recovered = []
    with immediate(conn):
        for r in conn.execute("SELECT run_id, as_of_date, mode FROM runs WHERE state='running'").fetchall():
            conn.execute("UPDATE runs SET state='failed', error='abandoned' WHERE run_id=?", (r["run_id"],))
            audit.record(conn, "worker", "run.abandoned", r["run_id"])
            recovered.append((r["run_id"], r["as_of_date"], r["mode"]))
    for run_id, as_of, mode in recovered:
        request_run(conn, "recovery", as_of, RunMode(mode), actor="worker")
    return [r[0] for r in recovered]
