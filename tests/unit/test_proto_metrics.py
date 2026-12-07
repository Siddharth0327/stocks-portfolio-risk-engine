import math

import pandas as pd
import pytest

from risk_engine.calc.metrics import annualized_volatility, max_drawdown


def test_annualized_volatility():
    r = pd.Series([0.01, -0.01, 0.01, -0.01])
    assert annualized_volatility(r) == pytest.approx(math.sqrt(0.0004 / 3 * 252))


def test_max_drawdown():
    assert max_drawdown(pd.Series([0.10, -0.20, -0.10, 0.50])) == pytest.approx(-0.28)


def test_drawdown_from_starting_wealth():
    assert max_drawdown(pd.Series([-0.10, 0.05])) == pytest.approx(-0.10)


def test_no_drawdown():
    assert max_drawdown(pd.Series([0.01, 0.02])) == pytest.approx(0.0)
