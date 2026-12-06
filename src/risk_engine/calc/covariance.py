"""Covariance estimators and stock-level risk contribution (phase 6 groundwork).

A 250-observation sample covariance of 500 stocks is rank-deficient, so
contributions must not be reported from it without comparing alternatives.
`evaluate_estimators` does that comparison walk-forward with QLIKE on the
portfolio variance each estimator would have forecast.
"""
from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pandas as pd

CovFn = Callable[[pd.DataFrame], np.ndarray]


def sample_cov(returns: pd.DataFrame) -> np.ndarray:
    x = returns.to_numpy(dtype=float)
    return np.cov(x, rowvar=False, ddof=1).reshape(x.shape[1], x.shape[1])


def ewma_cov(returns: pd.DataFrame, lam: float = 0.94, init_obs: int = 30) -> np.ndarray:
    """Zero-mean EWMA covariance, initialised from the first `init_obs` rows."""
    x = returns.to_numpy(dtype=float)
    n = len(x)
    if n <= init_obs:
        raise ValueError(f"need more than {init_obs} rows")
    sigma0 = x[:init_obs].T @ x[:init_obs] / init_obs
    rest = x[init_obs:]
    k = len(rest)
    w = (1 - lam) * lam ** np.arange(k - 1, -1, -1)
    weighted = rest * np.sqrt(w)[:, None]
    return lam**k * sigma0 + weighted.T @ weighted


def ledoit_wolf(returns: pd.DataFrame) -> tuple[np.ndarray, float]:
    """Shrink the sample covariance towards mu*I (Ledoit & Wolf, 2004). Returns (cov, shrinkage)."""
    x = returns.to_numpy(dtype=float)
    n, p = x.shape
    x = x - x.mean(axis=0)
    s = x.T @ x / n
    mu = np.trace(s) / p
    s_fro2 = float((s * s).sum())
    d2 = s_fro2 - p * mu * mu
    b2_bar = (float(((x * x).sum(axis=1) ** 2).sum()) - n * s_fro2) / n**2
    b2 = min(b2_bar, d2)
    shrink = 0.0 if d2 <= 0 else float(np.clip(b2 / d2, 0.0, 1.0))
    return shrink * mu * np.eye(p) + (1 - shrink) * s, shrink


def portfolio_variance(weights: np.ndarray, cov: np.ndarray) -> float:
    return float(weights @ cov @ weights)


def risk_contributions(weights: pd.Series, cov: np.ndarray) -> pd.Series:
    """c_i = w_i (Sigma w)_i / sigma_p. Contributions sum to portfolio volatility."""
    w = weights.to_numpy(dtype=float)
    var = portfolio_variance(w, cov)
    if var <= 0:
        raise ValueError("portfolio variance must be positive")
    sigma = np.sqrt(var)
    return pd.Series(w * (cov @ w) / sigma, index=weights.index, name="risk_contribution")


def evaluate_estimators(returns: pd.DataFrame, weights: pd.Series, window: int,
                        estimators: dict[str, CovFn], test_days: int = 250) -> dict[str, float]:
    """Walk-forward QLIKE of next-day portfolio variance for each estimator (lower is better)."""
    w = weights.reindex(returns.columns).to_numpy(dtype=float)
    n = len(returns)
    start = max(window, n - test_days)
    if start >= n:
        raise ValueError("not enough history to evaluate estimators")
    port = returns.to_numpy(dtype=float) @ w
    scores: dict[str, float] = {}
    for name, fn in estimators.items():
        total = 0.0
        for t in range(start, n):
            cov = fn(returns.iloc[t - window:t])
            v = max(portfolio_variance(w, cov), 1e-18)
            total += port[t] ** 2 / v + np.log(v)
        scores[name] = total / (n - start)
    return scores
