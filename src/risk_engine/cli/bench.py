"""risk-bench: time a full-history run and a next-day incremental run on the synthetic market.

    risk-bench --stocks 500 --portfolios 10
    risk-bench --stocks 2000 --keep            # keep the temporary data directory afterwards

Uses a fresh temporary data directory, never $RISK_DATA_DIR. Prints wall time per
stage, total time and peak memory, so the targets in the technical design
(500 stocks, measured at 2,000) can be checked on the machine that will run it.
"""
from __future__ import annotations

import json
import random
import resource
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from ..pipeline import Env, queue
from ..pipeline.runner import STAGES, execute_run
from ..services import commands
from ..storage import DataDir, open_db, repo
from . import common

DAY1, DAY2 = "2026-12-04", "2026-12-07"  # a Friday and the Monday after


def _ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ")


def _run(env: Env, as_of: str) -> tuple[str, float, dict[str, float]]:
    rid, _ = queue.enqueue(env.conn, "manual", as_of, "normal", "bench", dedupe_key=f"bench:{as_of}")
    assert queue.claim_next(env.conn, env.code_commit) == rid
    t0 = time.perf_counter()
    state = execute_run(env, rid)
    total = time.perf_counter() - t0
    stages = {r["step"]: (_ts(r["ended_at"]) - _ts(r["started_at"])).total_seconds()
              for r in env.conn.execute("SELECT step, started_at, ended_at FROM run_steps WHERE run_id=?", (rid,))}
    if state == "completed" and not env.conn.execute(
            "SELECT accepted FROM data_versions d JOIN runs r USING(data_version) WHERE r.run_id=?", (rid,)).fetchone()[0]:
        raise common.CliError(f"benchmark run for {as_of} did not advance the baseline (open quality findings)")
    if state != "completed":
        row = env.conn.execute("SELECT error_code, error_message FROM runs WHERE run_id=?", (rid,)).fetchone()
        raise common.CliError(f"benchmark run for {as_of} {state}: {row['error_code']}: {row['error_message']}")
    return rid, total, stages


def main(argv: list[str] | None = None) -> int:
    p = common.base_parser("risk-bench", "Benchmark the pipeline on synthetic data.")
    p.add_argument("--stocks", type=int, default=100)
    p.add_argument("--portfolios", type=int, default=5, help="including one that holds every stock (default 5)")
    p.add_argument("--holdings", type=int, default=30, help="stocks per portfolio (default 30)")
    p.add_argument("--history-start", default="2016-01-01")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--keep", action="store_true", help="keep the temporary data directory")
    p.add_argument("--json", action="store_true", help="print results as JSON")
    args = p.parse_args(argv)

    def go() -> int:
        if args.stocks < 1 or args.portfolios < 1:
            raise common.CliError("--stocks and --portfolios must be at least 1", common.EXIT_USAGE)
        root = Path(tempfile.mkdtemp(prefix="risk-bench-"))
        try:
            return _bench(args, root)
        finally:
            if args.keep:
                print(f"data kept in {root}", file=sys.stderr)
            else:
                shutil.rmtree(root, ignore_errors=True)

    return common.run_main(go)


def _bench(args, root: Path) -> int:
    d = DataDir.open(root / "data")
    conn = open_db(d.control_db, d.backups)
    rng = random.Random(args.seed)
    symbols = [f"SYN{i:04d}" for i in range(args.stocks)]
    per = min(args.holdings, len(symbols))
    # portfolio 1 holds every stock, so the whole universe is tracked; the rest hold random subsets
    commands.create_portfolio(conn, "Bench universe", {s: rng.randint(1, 500) for s in symbols}, actor="bench")
    for n in range(1, args.portfolios):
        picks = rng.sample(symbols, per)
        commands.create_portfolio(conn, f"Bench {n + 1}", {s: rng.randint(1, 500) for s in picks}, actor="bench")
    sv, _ = repo.get_settings(conn)
    # The synthetic market has a few heavy-tailed names whose big moves would (correctly) be held for
    # review and stop the baseline advancing; the benchmark measures speed, so it raises that threshold.
    commands.update_settings(conn, {"history_start": args.history_start, "unexplained_move_threshold": 0.95},
                             sv, actor="bench")
    factory = common.synthetic_factory(conn, today=DAY1)
    env = Env.create(d, conn, factory, sleep=lambda s: None, code_commit=common.code_commit())
    results = {"stocks": args.stocks, "portfolios": args.portfolios, "holdings_per_portfolio": per,
               "history_start": args.history_start, "runs": {}}
    for label, day in (("full_history", DAY1), ("incremental", DAY2)):
        factory.world.today = day  # type: ignore[attr-defined]
        rid, total, stages = _run(env, day)
        results["runs"][label] = {"run_id": rid, "seconds": round(total, 3),
                                  "stages": {s: round(stages.get(s, 0.0), 3) for s in STAGES}}
    # ru_maxrss is KiB on Linux, bytes on macOS
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    results["peak_rss_mb"] = round(rss / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)
    results["data_dir_mb"] = round(sum(f.stat().st_size for f in d.root.rglob("*") if f.is_file()) / 1e6, 1)
    conn.close()
    if args.json:
        print(json.dumps(results, indent=2))
        return common.EXIT_OK
    print(f"{args.stocks} stocks, {args.portfolios} portfolios x {per} holdings, history from {args.history_start}")
    print(f"{'stage':<12}{'full':>10}{'incr':>10}")
    for s in STAGES:
        print(f"{s:<12}{results['runs']['full_history']['stages'][s]:>10.2f}"
              f"{results['runs']['incremental']['stages'][s]:>10.2f}")
    print(f"{'total':<12}{results['runs']['full_history']['seconds']:>10.2f}{results['runs']['incremental']['seconds']:>10.2f}")
    print(f"peak memory {results['peak_rss_mb']} MB, data on disk {results['data_dir_mb']} MB")
    return common.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
