import pandas as pd


def simple_returns(prices: pd.DataFrame) -> pd.DataFrame:
    """r_t = P_t / P_{t-1} - 1. Drop the first row, which has no return."""
    raise NotImplementedError


def portfolio_returns(returns: pd.DataFrame, weights: pd.Series) -> pd.Series:
    """Daily weighted sum, assuming rebalancing to `weights` every day.

    Match weights to columns by symbol name, not position.
    Raise ValueError if the symbols differ or the weights don't sum to 1.
    """
    raise NotImplementedError
