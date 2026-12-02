"""VaR and CVaR are reported as POSITIVE loss fractions (0.02 = 2% loss).

A negative value means even the tail quantile was a gain.
"""
import pandas as pd
from scipy.stats import norm

from .validation import check_confidence, check_returns


def historical_var(returns: pd.Series, confidence: float = 0.95) -> float:
    """Negated (1 - confidence) quantile, using linear interpolation."""
    check_confidence(confidence)
    check_returns(returns)
    return float(-returns.quantile(1 - confidence))


def historical_cvar(returns: pd.Series, confidence: float = 0.95) -> float:
    """Mean loss over returns at or below the (1 - confidence) quantile."""
    threshold = -historical_var(returns, confidence)
    return float(-returns[returns <= threshold].mean())


def parametric_var(returns: pd.Series, confidence: float = 0.95) -> float:
    """Normal assumption: -(mean + z * std), z = norm.ppf(1 - confidence), ddof=1."""
    check_confidence(confidence)
    check_returns(returns, min_obs=2)
    z = norm.ppf(1 - confidence)
    return float(-(returns.mean() + z * returns.std(ddof=1)))
