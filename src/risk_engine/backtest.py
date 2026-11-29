import pandas as pd


def rolling_var(returns: pd.Series, window: int = 250, confidence: float = 0.95) -> pd.Series:
    """Historical VaR forecast for day t using ONLY the `window` days before t.

    Same index as `returns`; the first `window` values are NaN.
    """
    raise NotImplementedError


def count_breaches(returns: pd.Series, var: pd.Series) -> int:
    """Days where the loss is strictly greater than VaR. Skip NaN forecasts."""
    raise NotImplementedError


def kupiec_pvalue(breaches: int, observations: int, confidence: float = 0.95) -> float:
    """Kupiec proportion-of-failures test.

    LR = -2 * [logL(p) - logL(x/n)], with p = 1 - confidence and
    logL(q) = (n - x) * ln(1 - q) + x * ln(q). LR ~ chi-square, 1 df.
    Must also work when x = 0 or x = n (hint: scipy.special.xlogy).
    """
    raise NotImplementedError
