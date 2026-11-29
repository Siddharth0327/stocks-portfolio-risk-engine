# Stocks Portfolio Risk Engine

Daily risk metrics for a portfolio of NSE stocks.

## Setup

    python -m venv .venv && source .venv/bin/activate
    pip install -e ".[dev,yahoo]"
    pytest

## Layout

| Module | Purpose | Status |
|---|---|---|
| `data.py` | Load and validate prices | done |
| `returns.py` | Asset and portfolio returns | to implement |
| `metrics.py` | Volatility, drawdown | to implement |
| `var.py` | Historical and parametric VaR, CVaR | to implement |
| `backtest.py` | Rolling VaR, breaches, Kupiec test | to implement |

Implement in table order. Run one file at a time, e.g. `pytest tests/test_returns.py`.

## Later

Correlation matrix and per-stock risk contribution, stress tests, Monte Carlo,
storage, dashboard or API, Groww data source.
