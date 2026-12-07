"""Shared input checks. Bad input raises instead of producing a quiet wrong number."""
import numpy as np
import pandas as pd


def check_returns(returns: pd.Series | pd.DataFrame, min_obs: int = 1) -> None:
    if len(returns) < min_obs:
        raise ValueError(f"need at least {min_obs} returns, got {len(returns)}")
    if not np.isfinite(returns.to_numpy(dtype=float)).all():
        raise ValueError("returns contain NaN or infinite values")


def check_confidence(confidence: float) -> None:
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1, e.g. 0.95")
