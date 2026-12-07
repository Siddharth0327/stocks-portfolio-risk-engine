"""One shared entry point for the daily worker and the what-if service.

`assess` turns a clean portfolio return history into result rows. It never
reads or writes storage and uses no information after the last return.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..domain.settings import Settings
from .backtest import fhs_backtest, fhs_var_series, historical_backtest
from .risk import fhs_estimate, tail_estimate
from .volatility import TRADING_DAYS, ewma_variance, qlike

SPARSE_TAIL = 5


@dataclass
class Assessment:
    as_of_date: str
    observations: int
    risk_rows: list[dict] = field(default_factory=list)
    backtest_rows: list[dict] = field(default_factory=list)
    vol_eval_rows: list[dict] = field(default_factory=list)
    forecasts: list[dict] = field(default_factory=list)  # to be issued into the forecast log


def _row(metric: str, value: float, model: str, status: str, obs: int, window: int,
         confidence: float | None = None, tail: int | None = None, horizon: int = 1) -> dict:
    return {"metric": metric, "confidence": confidence, "horizon": horizon, "value": float(value),
            "tail_count": tail, "observations": obs, "window": window, "model_version": model,
            "status": status}


def assess(returns: pd.Series, settings: Settings, backtests: bool = True) -> Assessment:
    """`returns`: portfolio return series, ISO-date index, no NaN, at least `window` long."""
    w = settings.window
    if len(returns) < w:
        raise ValueError(f"need at least {w} returns, got {len(returns)}")
    if returns.isna().any():
        raise ValueError("returns contain NaN")
    as_of = str(returns.index[-1])
    win = returns.iloc[-w:]
    base, chal = settings.model_version, settings.fhs_version
    live_hist = settings.live_var_model == "historical"
    out = Assessment(as_of_date=as_of, observations=len(returns))

    # volatility
    roll = float(win.std(ddof=1))
    v = ewma_variance(returns, settings.ewma_lambda, settings.ewma_init_obs)
    ew = float(np.sqrt(v.iloc[-1]))
    for name, val in (("vol_rolling", roll), ("vol_ewma", ew)):
        out.risk_rows.append(_row(f"{name}_1d", val, base, "live", len(win) if name == "vol_rolling"
                                  else len(returns), w))
        out.risk_rows.append(_row(f"{name}_ann", val * np.sqrt(TRADING_DAYS), base, "live",
                                  len(win) if name == "vol_rolling" else len(returns), w))
        out.forecasts.append({"metric": f"{name}_1d", "confidence": None, "value": val, "model_version": base})

    can_fhs = len(returns) >= w + settings.ewma_init_obs
    for c in settings.confidence_levels:
        t = tail_estimate(win, c)
        sparse = "sparse_tail" if t.tail_count < SPARSE_TAIL else None
        st_h = sparse or ("live" if live_hist else "challenger")
        out.risk_rows += [
            _row("var_hist", t.var_hist, base, st_h, t.observations, w, c, t.tail_count),
            _row("cvar_hist", t.cvar_hist, base, st_h, t.observations, w, c, t.tail_count),
            _row("var_normal", t.var_normal, base, "live" if live_hist else "challenger", t.observations, w, c),
        ]
        out.forecasts += [
            {"metric": "var_hist", "confidence": c, "value": t.var_hist, "model_version": base},
            {"metric": "cvar_hist", "confidence": c, "value": t.cvar_hist, "model_version": base},
        ]
        if can_fhs:
            f = fhs_estimate(returns, w, c, settings.ewma_lambda, settings.ewma_init_obs)
            st_f = sparse if (f.tail_count < SPARSE_TAIL) else ("challenger" if live_hist else "live")
            if f.tail_count < SPARSE_TAIL:
                st_f = "sparse_tail"
            out.risk_rows += [
                _row("var_fhs", f.var, chal, st_f, w, w, c, f.tail_count),
                _row("cvar_fhs", f.cvar, chal, st_f, w, w, c, f.tail_count),
            ]
            out.forecasts += [
                {"metric": "var_fhs", "confidence": c, "value": f.var, "model_version": chal},
                {"metric": "cvar_fhs", "confidence": c, "value": f.cvar, "model_version": chal},
            ]

    if backtests:
        for c in settings.confidence_levels:
            for model, fn in ((base, lambda c=c: historical_backtest(returns, w, c)),
                              (chal, lambda c=c: fhs_backtest(returns, w, c, settings.ewma_lambda,
                                                               settings.ewma_init_obs))):
                if model == chal and not can_fhs:
                    continue
                b = fn()
                out.backtest_rows.append({
                    "model_version": model, "confidence": c, "test_days": b.test_days,
                    "breaches": b.breaches, "expected_breaches": b.expected_breaches,
                    "kupiec_p": b.kupiec_p, "christoffersen_p": b.christoffersen_p,
                    "status": b.status, "as_of_date": as_of})
        if len(returns) > w:
            # QLIKE on days where both variance forecasts exist (forecast known before the day)
            roll_var = returns.rolling(w).var(ddof=1).shift(1)
            ew_var = v.shift(1)
            idx = roll_var.dropna().index.intersection(ew_var.dropna().index)
            if len(idx):
                r = returns.loc[idx]
                out.vol_eval_rows += [
                    {"model_version": f"{base}/ewma", "test_days": len(idx), "qlike": qlike(r, ew_var.loc[idx]),
                     "as_of_date": as_of},
                    {"model_version": f"{base}/rolling", "test_days": len(idx),
                     "qlike": qlike(r, roll_var.loc[idx]), "as_of_date": as_of},
                ]
    return out


__all__ = ["Assessment", "assess", "fhs_var_series"]
