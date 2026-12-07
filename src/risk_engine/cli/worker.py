"""risk-worker: the only process that fetches data, computes and publishes.

    risk-worker                 # long-running: schedule, catch-up, execute queued runs
    risk-worker --once          # recover, execute everything queued (plus any due scheduled run), exit

It holds an exclusive lock on $RISK_DATA_DIR/worker.lock for its whole life, so a
second worker exits at once (code 3). SIGTERM/SIGINT stop it between runs.
"""
from __future__ import annotations

import logging
import signal
import sys

from ..pipeline import queue
from ..pipeline.worker import drain, serve
from . import common

log = logging.getLogger("risk_engine.cli.worker")


def main(argv: list[str] | None = None) -> int:
    p = common.base_parser("risk-worker", "Run the risk engine worker.")
    common.add_source_arg(p)
    p.add_argument("--once", action="store_true", help="execute queued runs, then exit")
    p.add_argument("--max-runs", type=int, default=20, help="with --once: stop after this many runs (default 20)")
    p.add_argument("--poll", type=float, default=15.0, help="seconds between queue checks (default 15)")
    args = p.parse_args(argv)

    def go() -> int:
        d = common.data_dir(args)
        common.setup_logging(args.verbose, d, "worker.jsonl")
        env = common.build_env(d, args.source)
        try:
            if args.once:
                return _once(env, args.max_runs)
            return _serve(env, args.poll)
        except queue.WorkerAlreadyRunning:
            print("error: another worker is already running on this data directory", file=sys.stderr)
            return common.EXIT_BUSY
        finally:
            env.conn.close()

    return common.run_main(go)


def _once(env, max_runs: int) -> int:
    with queue.worker_lock(env.dir):
        recovered = queue.recover_stale(env.conn)
        if recovered:
            log.warning("recovered %d interrupted run(s); retries queued: %s", len(recovered), ", ".join(recovered))
        done = drain(env, limit=max_runs)
    failed = 0
    for rid in done:
        row = env.conn.execute("SELECT state, as_of_date, error_code, error_message FROM runs WHERE run_id=?",
                               (rid,)).fetchone()
        line = f"{rid}  as_of={row['as_of_date']}  {row['state']}"
        if row["error_code"]:
            line += f"  {row['error_code']}: {row['error_message']}"
            failed += row["state"] == "failed"
        print(line)
    if not done:
        print("queue empty: nothing to run")
    return common.EXIT_ERROR if failed else common.EXIT_OK


def _serve(env, poll: float) -> int:
    stop = {"flag": False}

    def handle(signum, _frame):
        log.info("received %s; stopping after the current run", signal.Signals(signum).name)
        stop["flag"] = True

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    log.info("worker started (data dir %s, commit %s)", env.dir.root, env.code_commit)
    serve(env, poll_seconds=poll, should_stop=lambda: stop["flag"])
    log.info("worker stopped")
    return common.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
