"""VaR and CVaR are reported as POSITIVE loss fractions (0.02 = 2% loss)."""
import pandas as pd


def historical_var(returns: pd.Series, confidence: float = 0.95) -> float:
    """Negated (1 - confidence) quantile, using linear interpolation."""
    raise NotImplementedError


def historical_cvar(returns: pd.Series, confidence: float = 0.95) -> float:
    """Mean loss over returns at or below the (1 - confidence) quantile."""
    raise NotImplementedError


def parametric_var(returns: pd.Series, confidence: float = 0.95) -> float:
    """Normal assumption: -(mean + z * std), z = norm.ppf(1 - confidence), ddof=1."""
    raise NotImplementedError
