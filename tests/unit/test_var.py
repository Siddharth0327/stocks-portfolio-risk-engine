import pandas as pd
import pytest

from risk_engine.calc.var import historical_cvar, historical_var, parametric_var

# -0.10, -0.09, ..., 0.10 (21 points), so the 5% quantile is exactly -0.09
R = pd.Series([i / 100 for i in range(-10, 11)])


def test_historical_var():
    assert historical_var(R, 0.95) == pytest.approx(0.09)


def test_historical_cvar():
    assert historical_cvar(R, 0.95) == pytest.approx(0.095)


def test_parametric_var():
    r = pd.Series([-0.01, 0.0, 0.01])  # mean 0, sample std 0.01
    assert parametric_var(r, 0.95) == pytest.approx(0.01644854, abs=1e-7)
