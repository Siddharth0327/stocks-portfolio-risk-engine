"""Per-portfolio computation shared by the daily worker and the what-if service.

One code path means a what-if number can never disagree with the number the
daily run would publish for the same holdings and the same data version.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..calc import (
    assess,
    current_weights,
    portfolio_series,
    select_history,
    total_returns,
)
from ..calc.assess import Assessment
from ..domain.settings import Settings
from .calendar import TradingCalendar

SERIES_TAIL = 260


@dataclass
class PortfolioComputation:
    status: str  # ok | no_prices | insufficient_history | missing_return | no_holdings
    reasons: list[dict] = field(default_factory=list)
    as_of: str | None = None
    value: float | None = None
    weights: dict[int, float] = field(default_factory=dict)
    assessment: Assessment | None = None
    series_tail: dict[str, float] = field(default_factory=dict)
    history_start: str | None = None
    history_sessions: int = 0


def effective_calendar(base: TradingCalendar, non_sessions: list[str]) -> TradingCalendar:
    overrides = {**base.overrides, **{d: False for d in non_sessions}}
    return TradingCalendar(base.holidays, overrides, base.covered_until)


def compute_portfolio(prices: pd.DataFrame, holdings: list[tuple[int, int]], as_of: str,
                      settings: Settings, calendar: TradingCalendar, backtests: bool = True
                      ) -> PortfolioComputation:
    """`prices`: primary-source rows (instrument_id, trade_date, close_source, close_adj)."""
    if not holdings:
        return PortfolioComputation("no_holdings", [{"reason": "no holdings"}])
    ids = [int(i) for i, _ in holdings]
    p = prices[prices["instrument_id"].isin(ids) & (prices["trade_date"] <= as_of)]
    if p.empty:
        return PortfolioComputation("no_prices", [{"reason": "no prices for any holding"}], as_of)
    first = str(p["trade_date"].min())
    sessions = calendar.sessions(first, as_of)
    adj = p.pivot(index="trade_date", columns="instrument_id", values="close_adj").reindex(columns=ids)
    adj = adj.reindex(sessions)
    returns = total_returns(adj, sessions)
    sel = select_history(returns, settings.window)
    if sel.status != "ok":
        return PortfolioComputation(sel.status, sel.reasons, as_of)
    latest = p[p["trade_date"] == as_of].set_index("instrument_id")["close_source"]
    qty = pd.Series({int(i): int(q) for i, q in holdings}, dtype="float64")
    try:
        w = current_weights(qty, latest)
    except ValueError as err:
        return PortfolioComputation("no_prices", [{"reason": str(err)}], as_of)
    series = portfolio_series(sel.returns, w)
    a = assess(series, settings, backtests=backtests)
    value = float((qty * latest.reindex(qty.index)).sum())
    tail = series.iloc[-SERIES_TAIL:]
    return PortfolioComputation(
        "ok", [], a.as_of_date, value, {int(k): float(v) for k, v in w.items()}, a,
        {str(k): float(v) for k, v in tail.items()}, str(series.index[0]), len(series))


def result_body(comp: PortfolioComputation, meta: dict) -> dict:
    """JSON-safe results document. Raises ValueError on any non-finite number."""
    a = comp.assessment
    assert a is not None
    body = {
        "meta": {**meta, "as_of_date": comp.as_of, "history_start": comp.history_start,
                 "history_sessions": comp.history_sessions},
        "portfolio_value": comp.value,
        "weights": {str(k): v for k, v in comp.weights.items()},
        "risk": a.risk_rows, "backtests": a.backtest_rows, "volatility_eval": a.vol_eval_rows,
        "forecasts": a.forecasts, "series_tail": comp.series_tail,
    }
    _assert_finite(body)
    return body


def _assert_finite(obj, path: str = "") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_finite(v, f"{path}/{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _assert_finite(v, f"{path}[{i}]")
    elif isinstance(obj, float) and not np.isfinite(obj):
        raise ValueError(f"non-finite number at {path}")
