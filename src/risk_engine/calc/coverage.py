import pandas as pd
from scipy.special import xlogy
from scipy.stats import chi2

from .validation import check_confidence, check_returns


def rolling_var(returns: pd.Series, window: int = 250, confidence: float = 0.95) -> pd.Series:
    """Historical VaR forecast for day t using ONLY the `window` days before t.

    Same index as `returns`; the first `window` values are NaN.
    """
    check_confidence(confidence)
    check_returns(returns)
    if window < 1:
        raise ValueError("window must be at least 1")
    # shift(1) keeps day t out of its own forecast
    return -returns.rolling(window).quantile(1 - confidence).shift(1)


def count_breaches(returns: pd.Series, var: pd.Series) -> int:
    """Days where the loss is strictly greater than VaR. Skip NaN forecasts."""
    if not returns.index.equals(var.index):
        raise ValueError("returns and var must share the same index")
    # a comparison with NaN is False, so days without a forecast are skipped
    return int((-returns > var).sum())


def kupiec_pvalue(breaches: int, observations: int, confidence: float = 0.95) -> float:
    """Kupiec proportion-of-failures test.

    LR = -2 * [logL(p) - logL(x/n)], with p = 1 - confidence and
    logL(q) = (n - x) * ln(1 - q) + x * ln(q). LR ~ chi-square, 1 df.
    Must also work when x = 0 or x = n.
    """
    check_confidence(confidence)
    if observations < 1 or not 0 <= breaches <= observations:
        raise ValueError("need observations >= 1 and 0 <= breaches <= observations")

    def log_likelihood(q: float) -> float:
        # xlogy returns 0 for 0 * log(0)
        return xlogy(observations - breaches, 1 - q) + xlogy(breaches, q)

    lr = -2 * (log_likelihood(1 - confidence) - log_likelihood(breaches / observations))
    return float(chi2.sf(max(lr, 0.0), df=1))
