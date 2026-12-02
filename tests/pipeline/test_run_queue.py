import pytest

from risk_engine.domain.types import RunMode, RunState
from risk_engine.services import runs
from risk_engine.storage.sqlite import open_control_db


@pytest.fixture
def conn(tmp_path):
    return open_control_db(tmp_path / "c.db")


def state(conn, rid):
    return conn.execute("SELECT state FROM runs WHERE run_id=?", (rid,)).fetchone()[0]


def test_duplicate_requests_return_same_run(conn):
    a, created_a = runs.request_run(conn, "ui", "2026-12-01")
    b, created_b = runs.request_run(conn, "schedule", "2026-12-01")
    assert a == b and created_a and not created_b
    c, created_c = runs.request_run(conn, "ui", "2026-12-01", RunMode.PREVIEW)
    assert c != a and created_c  # preview is a different request
    d, _ = runs.request_run(conn, "ui", "2026-12-02")
    assert d != a


def test_only_one_running_and_fifo(conn):
    first, _ = runs.request_run(conn, "t", "2026-12-01")
    second, _ = runs.request_run(conn, "t", "2026-12-02")
    assert runs.claim_next_run(conn) == first
    assert runs.claim_next_run(conn) is None  # one already running
    runs.finish_run(conn, first, RunState.COMPLETED)
    assert runs.claim_next_run(conn) == second


def test_requeue_after_claim_is_allowed(conn):
    a, _ = runs.request_run(conn, "t", "2026-12-01")
    runs.claim_next_run(conn)
    b, created = runs.request_run(conn, "t", "2026-12-01")  # new request while first is running
    assert created and b != a


def test_cancel_queued_and_running(conn):
    q, _ = runs.request_run(conn, "t", "2026-12-01")
    assert runs.request_cancel(conn, q, "me") == "cancelled" and state(conn, q) == "cancelled"
    r, _ = runs.request_run(conn, "t", "2026-12-02")
    runs.claim_next_run(conn)
    assert runs.request_cancel(conn, r, "me") == "running"
    assert runs.cancel_requested(conn, r)


def test_recover_abandoned_requeues(conn):
    r, _ = runs.request_run(conn, "t", "2026-12-01")
    runs.claim_next_run(conn)
    recovered = runs.recover_abandoned(conn)
    assert recovered == [r]
    row = conn.execute("SELECT state,error FROM runs WHERE run_id=?", (r,)).fetchone()
    assert (row[0], row[1]) == ("failed", "abandoned")
    assert conn.execute("SELECT count(*) FROM runs WHERE state='queued' AND trigger='recovery'").fetchone()[0] == 1


def test_audit_trail(conn):
    r, _ = runs.request_run(conn, "ui", "2026-12-01", actor="me")
    runs.claim_next_run(conn)
    runs.finish_run(conn, r, RunState.FAILED, "boom")
    actions = [x[0] for x in conn.execute("SELECT action FROM audit_log ORDER BY event_id")]
    assert actions == ["run.requested", "run.started", "run.failed"]


def test_finish_requires_terminal_state(conn):
    with pytest.raises(ValueError):
        runs.finish_run(conn, "x", RunState.RUNNING)
