# Stocks Portfolio Risk Engine

> Design baseline: see the [architecture](docs/architecture.md), [technical design](docs/technical-design.md), and [design discussion](docs/design-discussion.md).

Daily risk metrics (volatility, VaR, CVaR, backtests) for portfolios of NSE stocks.
A single worker process fetches prices, checks their quality, computes risk and
publishes results; everything else only queues requests or reads results.

## Setup

    python -m venv .venv && source .venv/bin/activate
    pip install -e ".[dev,yahoo]"
    pytest

All state lives in a data directory outside the repository. Every command reads it
from `RISK_DATA_DIR` (or `--data-dir`):

    export RISK_DATA_DIR=$HOME/risk-data

## Try it on synthetic data

The synthetic source is a deterministic fake market (`sources/synthetic.py`), so the
whole pipeline runs offline. Any symbol gets a made-up price history.

    export RISK_DATA_DIR=/tmp/risk-demo
    risk-portfolio create Core RELIANCE=10 TCS=5 INFY=20
    risk-enqueue                          # queue a run for the latest session
    risk-worker --once --source synthetic # execute the queue, then exit
    risk-status                           # runs, worker health, findings needing a decision
    risk-portfolio show 1                 # the published risk figures

The first command that runs the worker records the source in
`$RISK_DATA_DIR/config/source.json`; later commands refuse a different source, so one
data directory never mixes fake and real prices. `RISK_SYNTHETIC_TODAY=YYYY-MM-DD`
pins the synthetic market's date.

For real prices use `--source yahoo` (or `export RISK_SOURCE=yahoo`) with a fresh
data directory.

## Commands

| Command | What it does |
|---|---|
| `risk-worker` | Long-running worker: daily schedule with catch-up, runs queued requests one at a time. Holds `worker.lock`, so a second worker exits with code 3. SIGTERM/SIGINT stop it between runs. Logs JSON lines to `logs/worker.jsonl`. |
| `risk-worker --once` | Recover interrupted runs, execute everything queued, exit. Non-zero exit if a run failed. |
| `risk-enqueue` | Queue a run (`--as-of`, `--mode preview`). Duplicates coalesce. `--trigger schedule` queues only if a scheduled run is due; this is what a daily timer calls. |
| `risk-portfolio` | `create NAME SYM=QTY ...`, `set ID SYM=QTY ...` (new holdings version), `list`, `show ID [--json]`. |
| `risk-status` | Worker health, recent runs, open quality findings; `--steps RUN_ID` shows one run's stages. |
| `risk-backup` | `create [--dest DIR] [--verify]`, `list`, `prune --keep N`, `verify BACKUP`, `restore BACKUP --target EMPTY_DIR`. Backups go to `--root`, else `$RISK_BACKUP_DIR`, else `$RISK_DATA_DIR/backups`. |
| `risk-bench` | Time a full-history run and a next-day incremental run on N synthetic stocks (`--stocks 500`). Uses a temporary directory. |
| `risk-ui` | Start the Streamlit UI on 127.0.0.1 (needs the `ui` extra and `ui/app.py`). |
| `risk-report` | Developer tool: quick report from `prices.csv` and `weights.csv`, outside the pipeline. |

Changes go through the service layer (`services/commands.py`), which validates,
versions and audits them. Quality findings that need a decision are listed by
`risk-status` and decided through the services (UI to follow).

## Backups

    risk-backup create --dest /mnt/other-disk/risk-$(date +%F)
    risk-backup verify /mnt/other-disk/risk-2026-12-07
    risk-backup restore /mnt/other-disk/risk-2026-12-07 --target $HOME/risk-data-restored

Safe while the worker runs: the control database is copied with SQLite's online
backup API, then the data files, which are write-once. Each backup has a
`MANIFEST.json` with the SHA-256 of every file. `verify` re-hashes everything and
checks that the accepted data version and every published result can be read back.
`restore` verifies first, writes only into an empty directory, and verifies the copy.
The default location is inside the data directory; put real backups on another disk
by setting `RISK_BACKUP_DIR`. `risk-backup prune --keep 14` deletes all but the newest 14.

## Running it daily

`deploy/systemd/` has user units that start the worker and the dashboard at boot,
add a backstop timer for the daily run (20:30 Asia/Kolkata) and take a verified
nightly backup with retention. Install with `deploy/systemd/install.sh`; details,
checks and restore steps are in [docs/deployment.md](docs/deployment.md).

## Layout

| Package | Purpose |
|---|---|
| `domain/` | Types, settings, errors; no I/O |
| `calc/` | Returns, volatility, VaR/CVaR, backtests, covariance |
| `sources/` | Yahoo adapter, NSE bhavcopy parser, synthetic market |
| `quality/` | Data quality rules and finding resolution |
| `storage/` | Data directory layout, SQLite control DB, Parquet datasets, raw evidence |
| `pipeline/` | Queue, worker loop, run stages, trading calendar |
| `services/` | Commands (writes) and queries (reads) used by the CLI and UI |
| `cli/` | The commands above |

## Assumptions

- VaR and CVaR are 1-day figures, reported as positive loss fractions.
- Weights come from current quantities and the latest as-traded close.
- NSE holidays are not built in: add them to `config/calendar.json`, or confirm a
  market-wide gap when the engine flags one.
- Kupiec tests only how often VaR is breached, not whether breaches cluster.
