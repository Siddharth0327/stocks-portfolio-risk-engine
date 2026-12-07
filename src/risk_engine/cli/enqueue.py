"""risk-enqueue: queue a run for the worker. Never fetches or computes anything itself.

    risk-enqueue                          # manual run for the latest session ("Run now")
    risk-enqueue --as-of 2026-12-04       # a specific session
    risk-enqueue --mode preview           # compute, but never move the baseline or publish
    risk-enqueue --trigger schedule       # what the daily timer calls: queue only if a run is due

Duplicate requests coalesce: the existing queued run id is printed instead.
"""
from __future__ import annotations

import argparse
import sys
from datetime import UTC, date, datetime

from ..pipeline import queue
from ..services import commands
from . import common


def _iso_date(s: str) -> str:
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {s!r}") from err


def main(argv: list[str] | None = None) -> int:
    p = common.base_parser("risk-enqueue", "Queue a risk run for the worker.")
    p.add_argument("--trigger", choices=("manual", "schedule"), default="manual")
    p.add_argument("--as-of", type=_iso_date, help="target session YYYY-MM-DD (manual only; default: latest session)")
    p.add_argument("--mode", choices=("normal", "preview"), default="normal")
    p.add_argument("--actor", default="cli", help="name recorded in the audit log (default: cli)")
    args = p.parse_args(argv)

    def go() -> int:
        d = common.data_dir(args)
        conn = common.open_control_db(d)
        try:
            if args.trigger == "schedule":
                if args.as_of or args.mode != "normal":
                    raise common.CliError("--trigger schedule takes no --as-of or --mode", common.EXIT_USAGE)
                target = queue.due_scheduled(conn, d, datetime.now(UTC))
                if target is None:
                    print("nothing due (already run, paused, no portfolios, or waiting before a retry)")
                    return common.EXIT_OK
                rid, created = queue.enqueue(conn, "schedule", target, "normal", "system",
                                             dedupe_key=f"schedule:{target}")
            else:
                rid, created = commands.trigger_run(conn, d, args.mode, args.actor, args.as_of)
            as_of = conn.execute("SELECT as_of_date FROM runs WHERE run_id=?", (rid,)).fetchone()[0]
            print(f"{rid}  as_of={as_of}  {'queued' if created else 'already queued'}")
            return common.EXIT_OK
        finally:
            conn.close()

    return common.run_main(go)


if __name__ == "__main__":
    sys.exit(main())
