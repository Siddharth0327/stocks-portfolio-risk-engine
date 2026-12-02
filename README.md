# Stocks Portfolio Risk Engine

> Design baseline: see the [architecture](docs/architecture.md), [technical design](docs/technical-design.md), and [design discussion](docs/design-discussion.md).

Daily risk metrics for a portfolio of NSE stocks.

## Setup

    python -m venv .venv && source .venv/bin/activate
    pip install -e ".[dev,yahoo]"
    pytest

## Layout

| Module | Purpose | Status |
|---|---|---|
| `data.py` | Load and validate prices | done |
| `returns.py` | Asset and portfolio returns | done |
| `metrics.py` | Volatility, drawdown | done |
| `var.py` | Historical and parametric VaR, CVaR | done |
| `backtest.py` | Rolling VaR, breaches, Kupiec test | done |
| `validation.py` | Shared input checks | done |
| `report.py` | Command-line risk report | done |

## Run a report

    python -m risk_engine.report prices.csv weights.csv

`prices.csv` has a `date` column plus one column per symbol. `weights.csv` has
`symbol,weight` rows, with weights summing to 1. Options: `--confidence`, `--window`.

To save NSE prices from Yahoo Finance in that format:

    python -c "from risk_engine.data import load_yahoo; load_yahoo(['INFY.NS','TCS.NS'], '2022-01-01').rename_axis('date').to_csv('prices.csv')"

## Assumptions

- The portfolio is rebalanced to the target weights daily.
- VaR and CVaR are 1-day figures, reported as positive loss fractions.
- Kupiec tests only how often VaR is breached, not whether breaches cluster.

## Later

Correlation matrix and per-stock risk contribution, stress tests, Monte Carlo,
storage, dashboard or API, Groww data source.

## Build status (against docs/technical-design.md §16)

| Milestone | Status |
|---|---|
| 1. Source and bhavcopy data trial | not started (needs live network access) |
| 2. Domain types, SQLite migrations, paths, manifests, run queue | done (offline-tested) |
| 3. Source adapters and fixtures | done on synthetic fixtures; real formats unverified |
| 4. Quality rules, comparisons, decisions | rules, mismatch check, persistent decisions done; not yet wired to a runner |
| 5. Calculations | prototype moved to `risk_engine/calc/`; not yet adapted |
| 6-7. Runner, publishing, UI, deployment | pending |
