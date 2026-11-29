import pandas as pd


def annualized_volatility(returns: pd.Series, periods: int = 252) -> float:
    """Sample standard deviation (ddof=1) scaled by sqrt(periods)."""
    raise NotImplementedError


def max_drawdown(returns: pd.Series) -> float:
    """Largest peak-to-trough fall in wealth, as a negative number (or 0).

    Wealth starts at 1.0 BEFORE the first return, and that counts as a peak.
    """
    raise NotImplementedError
