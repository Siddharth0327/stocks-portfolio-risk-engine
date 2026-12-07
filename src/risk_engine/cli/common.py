"""Shared plumbing for the command-line tools: data directory, database, source and logging.

Every command reads `RISK_DATA_DIR` (or `--data-dir`). Commands that fetch market
data also need a source: `yahoo` (real data, needs the `yahoo` extra) or
`synthetic` (the deterministic fake market from `sources/synthetic.py`). The first
command that builds a worker environment records the source in
`config/source.json`; later commands refuse a different one, so a data directory
can never mix fake and real prices.
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..domain.errors import RiskEngineError
from ..pipeline import Env
from ..storage import DataDir, open_db, repo
from ..storage.fsutil import read_json, write_json_atomic

SOURCES = ("yahoo", "synthetic")
EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_BUSY = 0, 1, 2, 3


class CliError(RiskEngineError):
    """A user-facing failure: printed without a traceback, exit code 1 unless set."""

    def __init__(self, message: str, code: int = EXIT_ERROR):
        super().__init__(message)
        self.exit_code = code


# ---- arguments ---------------------------------------------------------------
def base_parser(prog: str, description: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog, description=description)
    p.add_argument("--data-dir", help="data directory (default: $RISK_DATA_DIR)")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return p


def add_source_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument("--source", choices=SOURCES,
                   help="primary price source (default: $RISK_SOURCE, else the one recorded in the data "
                        "directory, else yahoo)")


def data_dir(args: argparse.Namespace) -> DataDir:
    raw = args.data_dir or os.environ.get("RISK_DATA_DIR")
    if not raw:
        raise CliError("RISK_DATA_DIR is not set; pass --data-dir or export an absolute path outside the repository",
                       EXIT_USAGE)
    return DataDir.open(Path(raw).expanduser())


def open_control_db(d: DataDir):
    return open_db(d.control_db, d.backups)


# ---- source -----------------------------------------------------------------------
def _source_file(d: DataDir) -> Path:
    return d.config / "source.json"


def resolve_source(d: DataDir, requested: str | None) -> str:
    path = _source_file(d)
    recorded = read_json(path)["source"] if path.exists() else None
    chosen = requested or os.environ.get("RISK_SOURCE") or recorded or "yahoo"
    if chosen not in SOURCES:
        raise CliError(f"unknown source {chosen!r}; choose one of {', '.join(SOURCES)}", EXIT_USAGE)
    if recorded and recorded != chosen:
        raise CliError(f"this data directory holds {recorded} data; refusing to mix in {chosen}. "
                       "Use a different RISK_DATA_DIR.", EXIT_USAGE)
    if not recorded:
        write_json_atomic(path, {"source": chosen, "recorded_at": datetime.now(UTC).isoformat()})
    return chosen


def synthetic_factory(conn, today: str | None = None) -> Callable:
    """A Yahoo-shaped adapter over the synthetic market.

    Any symbol a portfolio or the watchlist names gets a deterministic price path,
    so the synthetic market grows as portfolios are added. The market's "today" is
    `RISK_SYNTHETIC_TODAY` if set, else the local date in the engine's time zone.
    """
    from ..sources.synthetic import SyntheticWorld

    if today is None:
        _, settings = repo.get_settings(conn)
        today = os.environ.get("RISK_SYNTHETIC_TODAY") or \
            datetime.now(UTC).astimezone(ZoneInfo(settings.timezone)).date().isoformat()
    world = SyntheticWorld([], start="2014-01-01", today=today)

    def downloader(symbols: Sequence[str], start: str, end_excl: str):
        for ysym in symbols:
            sym = ysym[:-3] if ysym.endswith(".NS") else ysym
            if sym not in world.symbols:
                world.symbols.append(sym)
        return world.downloader(symbols, start, end_excl)

    def factory(store):
        from ..sources.yahoo import YahooAdapter

        return YahooAdapter(store, downloader=downloader)

    factory.world = world  # type: ignore[attr-defined]  # for tests and the benchmark
    return factory


def yahoo_factory() -> Callable:
    try:
        import yfinance  # noqa: F401
    except ImportError as err:
        raise CliError('the yahoo source needs yfinance: pip install -e ".[yahoo]"', EXIT_USAGE) from err
    from ..sources.yahoo import YahooAdapter

    return lambda store: YahooAdapter(store)


def code_commit() -> str:
    env = os.environ.get("RISK_CODE_COMMIT")
    if env:
        return env
    try:
        out = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], cwd=Path(__file__).resolve().parent,
                             capture_output=True, text=True, timeout=5, check=False)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def build_env(d: DataDir, source: str | None) -> Env:
    conn = open_control_db(d)
    chosen = resolve_source(d, source)
    factory = synthetic_factory(conn) if chosen == "synthetic" else yahoo_factory()
    return Env.create(d, conn, factory, code_commit=code_commit())


# ---- logging ----------------------------------------------------------------------
class JsonLines(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        body = {"ts": datetime.fromtimestamp(record.created, UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "level": record.levelname, "logger": record.name, "event": record.getMessage()}
        if record.exc_info:
            body["error"] = self.formatException(record.exc_info)
        return json.dumps(body, default=str)


def setup_logging(verbose: bool, d: DataDir | None = None, logfile: str | None = None) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    err = logging.StreamHandler(sys.stderr)
    err.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(err)
    if d is not None and logfile:
        fh = logging.handlers.RotatingFileHandler(d.logs / logfile, maxBytes=5 * 1024 * 1024, backupCount=5)
        fh.setFormatter(JsonLines())
        root.addHandler(fh)


def run_main(fn: Callable[[], int]) -> int:
    """Turn expected failures into a one-line message and an exit code."""
    try:
        return fn()
    except CliError as err:
        print(f"error: {err}", file=sys.stderr)
        return err.exit_code
    except RiskEngineError as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        return 130
