import numpy as np
import pandas as pd

from .validation import check_returns


def annualized_volatility(returns: pd.Series, periods: int = 252) -> float:
    """Sample standard deviation (ddof=1) scaled by sqrt(periods)."""
    check_returns(returns, min_obs=2)
    return float(returns.std(ddof=1) * np.sqrt(periods))


def max_drawdown(returns: pd.Series) -> float:
    """Largest peak-to-trough fall in wealth, as a negative number (or 0).

    Wealth starts at 1.0 BEFORE the first return, and that counts as a peak.
    """
    check_returns(returns)
    wealth = (1 + returns).cumprod()
    peak = wealth.cummax().clip(lower=1.0)
    return float((wealth / peak - 1).min())
