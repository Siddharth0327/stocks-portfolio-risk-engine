"""Walk-forward VaR backtests: breach counts, Kupiec and Christoffersen tests.

Every forecast for day t uses only data strictly before t. The Kupiec and the
Christoffersen tests need enough breaches to be informative; sparse cases are
labelled instead of reporting a misleadingly precise p-value.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.special import xlogy
from scipy.stats import chi2

from ..backtest import count_breaches, kupiec_pvalue, rolling_var
from .volatility import ewma_variance

MIN_BREACHES_FOR_INDEPENDENCE = 5


def breach_series(returns: pd.Series, var: pd.Series) -> pd.Series:
    """1 where loss > VaR, over days that have a forecast (NaN forecast days dropped)."""
    mask = var.notna()
    return (-returns[mask] > var[mask]).astype(int)


def christoffersen_independence(hits: pd.Series) -> float | None:
    """LR test that breach today does not depend on breach yesterday (chi-square, 1 df).

    Returns None when breaches are too sparse for the test to say anything.
    """
    h = hits.to_numpy(dtype=int)
    if len(h) < 2 or h.sum() < MIN_BREACHES_FOR_INDEPENDENCE:
        return None
    prev, cur = h[:-1], h[1:]
    n00 = int(((prev == 0) & (cur == 0)).sum())
    n01 = int(((prev == 0) & (cur == 1)).sum())
    n10 = int(((prev == 1) & (cur == 0)).sum())
    n11 = int(((prev == 1) & (cur == 1)).sum())
    if (n00 + n01) == 0 or (n10 + n11) == 0:
        return None
    pi01 = n01 / (n00 + n01)
    pi11 = n11 / (n10 + n11)
    pi = (n01 + n11) / (n00 + n01 + n10 + n11)
    ll0 = xlogy(n00 + n10, 1 - pi) + xlogy(n01 + n11, pi)
    ll1 = (xlogy(n00, 1 - pi01) + xlogy(n01, pi01) + xlogy(n10, 1 - pi11) + xlogy(n11, pi11))
    lr = max(-2.0 * (ll0 - ll1), 0.0)
    return float(chi2.sf(lr, df=1))


@dataclass(frozen=True)
class BacktestResult:
    confidence: float
    test_days: int
    breaches: int
    expected_breaches: float
    kupiec_p: float | None
    christoffersen_p: float | None
    status: str  # ok | sparse | skipped


def evaluate_var(returns: pd.Series, var: pd.Series, confidence: float) -> BacktestResult:
    mask = var.notna()
    days = int(mask.sum())
    if days == 0:
        return BacktestResult(confidence, 0, 0, 0.0, None, None, "skipped")
    breaches = count_breaches(returns, var)
    expected = days * (1 - confidence)
    kupiec = kupiec_pvalue(breaches, days, confidence)
    indep = christoffersen_independence(breach_series(returns, var))
    status = "ok" if expected >= MIN_BREACHES_FOR_INDEPENDENCE else "sparse"
    return BacktestResult(confidence, days, breaches, expected, kupiec, indep, status)


def historical_backtest(returns: pd.Series, window: int, confidence: float) -> BacktestResult:
    if len(returns) <= window:
        return BacktestResult(confidence, 0, 0, 0.0, None, None, "skipped")
    return evaluate_var(returns, rolling_var(returns, window, confidence), confidence)


def fhs_var_series(returns: pd.Series, window: int, confidence: float, lam: float = 0.94,
                   init_obs: int = 30) -> pd.Series:
    """FHS VaR forecast for each day t from data before t only (NaN until warmed up)."""
    v = ewma_variance(returns, lam, init_obs)
    sigma_prev = np.sqrt(v.shift(1))  # sigma_s known at s-1
    z = returns / sigma_prev
    zq = z.rolling(window, min_periods=window).quantile(1 - confidence)  # uses z up to t
    var_next = -np.sqrt(v) * zq  # forecast for t+1 made at t
    return var_next.shift(1)  # align forecast with the day it applies to


def fhs_backtest(returns: pd.Series, window: int, confidence: float, lam: float = 0.94,
                 init_obs: int = 30) -> BacktestResult:
    var = fhs_var_series(returns, window, confidence, lam, init_obs)
    if var.notna().sum() == 0:
        return BacktestResult(confidence, 0, 0, 0.0, None, None, "skipped")
    return evaluate_var(returns, var, confidence)
