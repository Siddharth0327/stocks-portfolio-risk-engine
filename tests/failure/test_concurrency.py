import multiprocessing as mp

from risk_engine.services import runs
from risk_engine.storage.lock import WorkerLock
from risk_engine.storage.sqlite import open_control_db


def _claim(db, out):
    conn = open_control_db(db)
    out.put(runs.claim_next_run(conn))


def test_parallel_claims_start_exactly_one_run(tmp_path):
    db = tmp_path / "c.db"
    conn = open_control_db(db)
    for d in ("2026-12-01", "2026-12-02", "2026-12-03"):
        runs.request_run(conn, "t", d)
    q = mp.Queue()
    procs = [mp.Process(target=_claim, args=(db, q)) for _ in range(6)]
    [p.start() for p in procs]
    [p.join() for p in procs]
    results = [q.get() for _ in procs]
    assert sum(r is not None for r in results) == 1
    assert conn.execute("SELECT count(*) FROM runs WHERE state='running'").fetchone()[0] == 1


def _dup_request(db, out):
    conn = open_control_db(db)
    out.put(runs.request_run(conn, "ui", "2026-12-01")[0])


def test_parallel_duplicate_clicks_make_one_run(tmp_path):
    db = tmp_path / "c.db"
    open_control_db(db)
    q = mp.Queue()
    procs = [mp.Process(target=_dup_request, args=(db, q)) for _ in range(6)]
    [p.start() for p in procs]
    [p.join() for p in procs]
    ids = {q.get() for _ in procs}
    assert len(ids) == 1


def test_worker_lock_is_exclusive_and_released(tmp_path):
    lock_a, lock_b = WorkerLock(tmp_path / "w.lock"), WorkerLock(tmp_path / "w.lock")
    assert lock_a.acquire()
    assert not lock_b.acquire()
    lock_a.release()
    assert lock_b.acquire()
    lock_b.release()
