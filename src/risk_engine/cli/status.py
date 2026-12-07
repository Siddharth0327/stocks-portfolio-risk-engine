"""risk-status: worker health, recent runs, and findings waiting for a decision."""
from __future__ import annotations

import json
import sys

from ..services import queries
from . import common


def main(argv: list[str] | None = None) -> int:
    p = common.base_parser("risk-status", "Show worker health, recent runs and open findings.")
    p.add_argument("--runs", type=int, default=10, help="how many recent runs to list (default 10)")
    p.add_argument("--steps", metavar="RUN_ID", help="show the stages of one run")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)

    def go() -> int:
        d = common.data_dir(args)
        conn = common.open_control_db(d)
        try:
            if args.steps:
                steps = queries.run_steps(conn, args.steps)
                if args.json:
                    print(json.dumps(steps, indent=2, default=str))
                for s in steps if not args.json else []:
                    print(f"{s['step']:<10} attempt {s['attempt']}  {s['state']:<7} "
                          f"{'reused' if s['reused'] else '':<7} {s['error_code'] or ''}")
                return common.EXIT_OK
            health = queries.health(conn, d)
            runs = queries.runs(conn, args.runs)
            review = queries.review_queue(conn)
            if args.json:
                print(json.dumps({"health": health, "runs": runs, "review": review}, indent=2, default=str))
                return common.EXIT_OK
            print(f"worker: {'running' if health['worker_alive'] else 'not running'}   queued: {health['queued']}   "
                  f"accepted data: {health['accepted_data_version'] or '-'}")
            if health["running"]:
                print(f"in progress: {health['running']['run_id']} (heartbeat {health['running']['heartbeat_at']})")
            print()
            for r in runs:
                err = f"  {r['error_code']}: {r['error_message']}" if r["error_code"] else ""
                print(f"{r['run_id']}  {r['trigger']:<8} {r['mode']:<7} as_of={r['as_of_date']}  {r['state']}{err}")
            if not runs:
                print("no runs yet: risk-enqueue, then risk-worker --once")
            if review:
                print(f"\n{len(review)} finding(s) need attention:")
                for f in review:
                    print(f"  {f['severity']:<5} {f['rule']:<28} {f.get('canonical_symbol') or '-':<12} "
                          f"{f['trade_date'] or '-'}  decision={f['decision'] or 'pending'}  {f['fingerprint']}")
            return common.EXIT_OK
        finally:
            conn.close()

    return common.run_main(go)


if __name__ == "__main__":
    sys.exit(main())
