"""Total returns, quantity-derived weights, and clean history selection.

Pure functions. Nothing here knows about storage, sources or the UI.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd


def total_returns(adj_close: pd.DataFrame, sessions: list[str]) -> pd.DataFrame:
    """r_t = P_t / P_{t-1} - 1 for *consecutive exchange sessions only*.

    `adj_close`: index = ISO trade date, columns = instrument_id.
    A return exists only when the instrument has a price on both session t and
    the previous calendar session; a gap gives NaN, never a bridged return.
    """
    if len(sessions) < 2:
        raise ValueError("need at least 2 sessions")
    wide = adj_close.reindex(sessions)
    prev = wide.shift(1)
    out = wide / prev - 1.0
    return out.iloc[1:]


def current_weights(quantities: pd.Series, latest_close: pd.Series) -> pd.Series:
    """w_i = q_i C_i / sum_j q_j C_j, matched by instrument id (never by position)."""
    if quantities.index.has_duplicates or latest_close.index.has_duplicates:
        raise ValueError("duplicate instruments")
    missing = quantities.index.difference(latest_close.dropna().index)
    if len(missing):
        raise ValueError(f"no latest close for {list(missing)}")
    if (quantities <= 0).any():
        raise ValueError("long-only: quantities must be positive")
    values = quantities.astype(float) * latest_close.reindex(quantities.index).astype(float)
    total = values.sum()
    if not np.isfinite(total) or total <= 0:
        raise ValueError("portfolio value must be positive")
    return values / total


@dataclass
class HistorySelection:
    returns: pd.DataFrame  # clean contiguous suffix, columns = held instruments
    status: str  # ok | insufficient_history | missing_return | no_prices
    reasons: list[dict] = field(default_factory=list)


def select_history(returns: pd.DataFrame, window: int) -> HistorySelection:
    """Pick the longest recent run of sessions where *every* held stock has a return.

    The required window is the last `window` sessions. Any gap inside it blocks
    the portfolio (status != ok). History before the first gap is not used, and
    nothing is forward-filled or silently dropped.
    """
    if returns.shape[1] == 0:
        return HistorySelection(returns.iloc[:0], "no_prices", [{"reason": "no holdings"}])
    n = len(returns)
    reasons: list[dict] = []
    for col in returns.columns:
        s = returns[col]
        first = s.first_valid_index()
        if first is None:
            reasons.append({"instrument_id": int(col), "reason": "no returns"})
            continue
        pos = returns.index.get_loc(first)
        if n - pos < window:
            reasons.append({"instrument_id": int(col), "reason": "insufficient_history",
                            "returns_available": int(n - pos), "required": window})
    if reasons:
        status = "no_prices" if any(r["reason"] == "no returns" for r in reasons) else "insufficient_history"
        return HistorySelection(returns.iloc[:0], status, reasons)
    tail = returns.iloc[-window:]
    bad = tail.isna()
    if bad.any().any():
        for col in tail.columns[bad.any()]:
            dates = list(tail.index[bad[col]])
            reasons.append({"instrument_id": int(col), "reason": "missing_return",
                            "dates": dates[:10], "count": len(dates)})
        return HistorySelection(returns.iloc[:0], "missing_return", reasons)
    ok_rows = ~returns.isna().any(axis=1)
    # longest clean suffix
    arr = ok_rows.to_numpy()
    start = n
    while start > 0 and arr[start - 1]:
        start -= 1
    return HistorySelection(returns.iloc[start:], "ok", [])


def portfolio_series(returns: pd.DataFrame, weights: pd.Series) -> pd.Series:
    """R_t = sum_i w_i r_{i,t} with today's weights (a hypothetical history)."""
    if set(weights.index) != set(returns.columns):
        raise ValueError("weights and returns must cover the same instruments")
    if not np.isclose(weights.sum(), 1.0, rtol=0, atol=1e-9):
        raise ValueError(f"weights must sum to 1, got {weights.sum():.12f}")
    if returns.isna().any().any():
        raise ValueError("returns contain NaN; select_history first")
    w = weights.reindex(returns.columns).to_numpy(dtype=float)
    return pd.Series(returns.to_numpy(dtype=float) @ w, index=returns.index, name="portfolio")
