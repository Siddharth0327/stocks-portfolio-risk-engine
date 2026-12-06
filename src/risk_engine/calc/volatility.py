"""Volatility baselines: rolling sample SD, EWMA variance, QLIKE."""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.signal import lfilter

TRADING_DAYS = 252


def rolling_volatility(returns: pd.Series, window: int = 250, annualize: bool = False) -> pd.Series:
    """Sample SD (n-1) of the last `window` returns; NaN until the window is full."""
    out = returns.rolling(window).std(ddof=1)
    return out * np.sqrt(TRADING_DAYS) if annualize else out


def ewma_variance(returns: pd.Series, lam: float = 0.94, init_obs: int = 30) -> pd.Series:
    """One-step-ahead zero-mean EWMA variance.

    Entry at position t is the forecast for day t+1 given returns through t.
    v is initialised with the mean squared return of the first `init_obs`
    observations (entry init_obs-1) and updated v_t = lam*v_{t-1} + (1-lam)*R_t^2
    afterwards. Earlier entries are NaN.
    """
    if not 0 < lam < 1:
        raise ValueError("lambda must be in (0, 1)")
    x = returns.to_numpy(dtype=float)
    n = len(x)
    if n < init_obs:
        raise ValueError(f"need at least {init_obs} returns for EWMA, got {n}")
    v = np.full(n, np.nan)
    v0 = float(np.mean(x[:init_obs] ** 2))
    v[init_obs - 1] = v0
    if n > init_obs:
        rest, _ = lfilter([1 - lam], [1, -lam], x[init_obs:] ** 2, zi=[lam * v0])
        v[init_obs:] = rest
    return pd.Series(v, index=returns.index, name="ewma_var_next")


def qlike(realized_returns: pd.Series, variance_forecasts: pd.Series) -> float:
    """Mean of R^2/v + ln v over aligned pairs (forecast known before R). Lower is better."""
    if not realized_returns.index.equals(variance_forecasts.index):
        raise ValueError("realized and forecast must share an index")
    mask = variance_forecasts.notna() & (variance_forecasts > 0)
    if not mask.any():
        raise ValueError("no valid forecasts to score")
    r2 = realized_returns[mask].to_numpy(dtype=float) ** 2
    v = variance_forecasts[mask].to_numpy(dtype=float)
    return float(np.mean(r2 / v + np.log(v)))
