"""Fixed-weight portfolio returns (CSV report and simple what-ifs): rebalanced to target weights daily."""
import numpy as np
import pandas as pd

from .validation import check_returns


def simple_returns(prices: pd.DataFrame) -> pd.DataFrame:
    """r_t = P_t / P_{t-1} - 1. Drop the first row, which has no return."""
    if len(prices) < 2:
        raise ValueError("need at least 2 prices")
    out = (prices / prices.shift(1) - 1).iloc[1:]
    check_returns(out)
    return out


def portfolio_returns(returns: pd.DataFrame, weights: pd.Series) -> pd.Series:
    """Daily weighted sum, assuming rebalancing to `weights` every day.

    Match weights to columns by symbol name, not position.
    Raise ValueError if the symbols differ or the weights don't sum to 1.
    """
    check_returns(returns)
    if weights.index.has_duplicates or returns.columns.has_duplicates:
        raise ValueError("duplicate symbols")
    if set(weights.index) != set(returns.columns):
        raise ValueError("weights and returns must cover the same symbols")
    if not np.isfinite(weights.to_numpy(dtype=float)).all():
        raise ValueError("weights contain NaN or infinite values")
    if not np.isclose(weights.sum(), 1.0, rtol=0, atol=1e-6):
        raise ValueError(f"weights must sum to 1, got {weights.sum():.6f}")
    return returns.dot(weights.reindex(returns.columns))
