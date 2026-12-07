"""risk-portfolio: create, edit and inspect portfolios from a terminal (service layer only).

    risk-portfolio create Core RELIANCE=10 TCS=5 INFY=20
    risk-portfolio set 1 RELIANCE=12 TCS=5            # replaces all holdings; new version
    risk-portfolio list
    risk-portfolio show 1                             # the currently published risk figures
"""
from __future__ import annotations

import json
import sys

from ..services import commands, queries
from . import common


def _holdings(pairs: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for pair in pairs:
        sym, sep, qty = pair.partition("=")
        if not sep or not sym.strip():
            raise common.CliError(f"holding {pair!r} must look like SYMBOL=QUANTITY", common.EXIT_USAGE)
        try:
            n = int(qty)
        except ValueError as err:
            raise common.CliError(f"{sym}: quantity {qty!r} is not a whole number", common.EXIT_USAGE) from err
        if sym.strip().upper() in {k.upper() for k in out}:
            raise common.CliError(f"duplicate symbol {sym}", common.EXIT_USAGE)
        out[sym.strip()] = n
    return out


def main(argv: list[str] | None = None) -> int:
    p = common.base_parser("risk-portfolio", "Manage portfolios.")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="create a portfolio")
    c.add_argument("name")
    c.add_argument("holdings", nargs="+", metavar="SYMBOL=QTY")
    s = sub.add_parser("set", help="replace a portfolio's holdings")
    s.add_argument("portfolio_id", type=int)
    s.add_argument("holdings", nargs="+", metavar="SYMBOL=QTY")
    sub.add_parser("list", help="list portfolios and their latest outcome")
    sh = sub.add_parser("show", help="print the published risk figures")
    sh.add_argument("portfolio_id", type=int)
    sh.add_argument("--json", action="store_true", help="print the full published result document")
    args = p.parse_args(argv)

    def go() -> int:
        d = common.data_dir(args)
        conn = common.open_control_db(d)
        try:
            return _dispatch(args, conn, d)
        finally:
            conn.close()

    return common.run_main(go)


def _dispatch(args, conn, d) -> int:
    if args.cmd == "create":
        pid = commands.create_portfolio(conn, args.name, _holdings(args.holdings), actor="cli")
        print(f"created portfolio {pid} ({args.name})")
    elif args.cmd == "set":
        row = conn.execute("SELECT holdings_version FROM portfolios WHERE portfolio_id=?", (args.portfolio_id,)).fetchone()
        if row is None:
            raise common.CliError(f"unknown portfolio {args.portfolio_id}")
        v = commands.set_holdings(conn, args.portfolio_id, _holdings(args.holdings), int(row[0]), actor="cli")
        print(f"portfolio {args.portfolio_id} holdings now at version {v}")
    elif args.cmd == "list":
        rows = queries.portfolios(conn)
        if not rows:
            print("no portfolios yet: risk-portfolio create NAME SYMBOL=QTY ...")
        for r in rows:
            held = " ".join(f"{s}={q}" for s, q in r["holdings"])
            print(f"{r['portfolio_id']:>3}  {r['name']:<20} v{r['holdings_version']}  "
                  f"latest={r['latest_state'] or '-'}  published={r['published_run'] or '-'}  {held}")
    elif args.cmd == "show":
        body = queries.published_result(conn, d, args.portfolio_id)
        if body is None:
            raise common.CliError(f"portfolio {args.portfolio_id} has no published result yet")
        if args.json:
            print(json.dumps(body, indent=2, sort_keys=True, default=str))
        else:
            _print_summary(body)
    return common.EXIT_OK


def _print_summary(body: dict) -> None:
    m = body["meta"]
    print(f"portfolio {m['portfolio_id']}  as of {m['as_of_date']}  run {m['run_id']}")
    print(f"value {body['portfolio_value']:,.2f}  history {m['history_start']} ({m['history_sessions']} sessions)")
    print(f"data {m['data_version']}  model {m['model_version']}")
    print()
    print(f"{'metric':<22}{'conf':>6}{'value':>12}{'obs':>7}  status")
    for r in body["risk"]:
        conf = f"{r['confidence']:.2f}" if r["confidence"] is not None else ""
        print(f"{r['metric']:<22}{conf:>6}{r['value']:>12.5f}{r['observations']:>7}  {r['status']}")


if __name__ == "__main__":
    sys.exit(main())
