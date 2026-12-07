import pandas as pd
import pytest

from risk_engine.calc.fixed_weights import portfolio_returns, simple_returns


def test_simple_returns():
    out = simple_returns(pd.DataFrame({"A": [100.0, 110.0, 99.0]}))
    assert out["A"].tolist() == pytest.approx([0.10, -0.10])


def test_weights_matched_by_name():
    r = pd.DataFrame({"A": [0.10], "B": [-0.02]})
    w = pd.Series({"B": 0.75, "A": 0.25})
    assert portfolio_returns(r, w).iloc[0] == pytest.approx(0.01)


@pytest.mark.parametrize("w", [{"A": 0.5, "B": 0.4}, {"A": 0.5, "C": 0.5}, {"A": 1.0}])
def test_bad_weights(w):
    r = pd.DataFrame({"A": [0.1], "B": [0.2]})
    with pytest.raises(ValueError):
        portfolio_returns(r, pd.Series(w))
