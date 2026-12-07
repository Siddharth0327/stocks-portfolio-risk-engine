"""The worker loop. One process, one run at a time, no external broker."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime

from . import queue
from .runner import Env, execute_run

log = logging.getLogger("risk_engine.worker")


def tick(env: Env, now: datetime | None = None) -> str | None:
    """One scheduling + execution step. Returns the run id executed, if any."""
    now = now or datetime.now(UTC)
    target = queue.due_scheduled(env.conn, env.dir, now)
    if target:
        queue.enqueue(env.conn, "schedule", target, "normal", "system", dedupe_key=f"schedule:{target}")
    run_id = queue.claim_next(env.conn, env.code_commit)
    if run_id is None:
        return None
    log.info("executing %s", run_id)
    state = execute_run(env, run_id)
    log.info("run %s finished: %s", run_id, state)
    return run_id


def drain(env: Env, now: datetime | None = None, limit: int = 20) -> list[str]:
    """Execute queued runs until the queue is empty (used by tests and one-shot CLI)."""
    done = []
    for _ in range(limit):
        rid = tick(env, now)
        if rid is None:
            break
        done.append(rid)
    return done


def serve(env: Env, poll_seconds: float = 15.0, should_stop: Callable[[], bool] = lambda: False) -> None:
    with queue.worker_lock(env.dir):
        recovered = queue.recover_stale(env.conn)
        if recovered:
            log.warning("recovered %d interrupted run(s)", len(recovered))
        while not should_stop():
            try:
                if tick(env) is None:
                    time.sleep(poll_seconds)
            except Exception:  # noqa: BLE001 - the loop must survive anything a single run does
                log.exception("worker tick failed")
                time.sleep(poll_seconds)
