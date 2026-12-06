"""Point-in-time VaR / CVaR estimates with observation and tail counts.

VaR and CVaR are positive loss fractions (0.02 = 2% loss), 1-day horizon.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..var import historical_cvar, historical_var, parametric_var
from .volatility import ewma_variance


@dataclass(frozen=True)
class TailEstimate:
    confidence: float
    observations: int
    tail_count: int
    var_hist: float
    cvar_hist: float
    var_normal: float


def tail_estimate(returns: pd.Series, confidence: float) -> TailEstimate:
    """Estimates from exactly the supplied returns (caller passes the model window)."""
    var = historical_var(returns, confidence)
    return TailEstimate(
        confidence=confidence,
        observations=len(returns),
        tail_count=int((returns <= -var).sum()),
        var_hist=var,
        cvar_hist=historical_cvar(returns, confidence),
        var_normal=parametric_var(returns, confidence),
    )


@dataclass(frozen=True)
class FhsEstimate:
    confidence: float
    var: float
    cvar: float
    sigma_next: float
    tail_count: int


def fhs_estimate(returns: pd.Series, window: int, confidence: float, lam: float = 0.94,
                 init_obs: int = 30) -> FhsEstimate:
    """Filtered historical simulation: EWMA volatility filter + empirical standardized shocks.

    VaR_{t+1} = sigma_{t+1} * (-q_alpha(z)), z_s = R_s / sigma_s over the last `window`
    filtered observations. Challenger to the plain historical baseline.
    """
    v = ewma_variance(returns, lam, init_obs)
    sigma = np.sqrt(v.shift(1))  # sigma_s: forecast for day s made at s-1
    z = (returns / sigma).dropna()
    if len(z) < window:
        raise ValueError(f"need {window} filtered observations, have {len(z)}")
    zw = z.iloc[-window:]
    q = float(zw.quantile(1 - confidence))
    sigma_next = float(np.sqrt(v.iloc[-1]))
    var = -sigma_next * q
    tail = zw[zw <= q]
    cvar = -sigma_next * float(tail.mean())
    return FhsEstimate(confidence, var, cvar, sigma_next, int(len(tail)))
