import math

import pandas as pd
import pytest

from risk_engine.calc.coverage import count_breaches, kupiec_pvalue, rolling_var


def test_rolling_var_has_no_lookahead():
    r = pd.Series([-0.01, -0.02, -0.03, -0.50])
    out = rolling_var(r, window=3, confidence=0.95)
    assert out.iloc[:3].isna().all()
    assert out.iloc[3] == pytest.approx(0.029)  # today's -50% must not count


def test_count_breaches():
    r = pd.Series([-0.50, -0.03, -0.02, 0.01])
    v = pd.Series([float("nan"), 0.02, 0.02, 0.02])
    assert count_breaches(r, v) == 1


def test_kupiec_expected_rate():
    assert kupiec_pvalue(5, 100, 0.95) == pytest.approx(1.0)


def test_kupiec_too_many_breaches():
    assert kupiec_pvalue(15, 100, 0.95) < 0.01


def test_kupiec_zero_breaches():
    p = kupiec_pvalue(0, 100, 0.95)
    assert not math.isnan(p) and p < 0.01
