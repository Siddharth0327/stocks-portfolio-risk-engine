"""Unit tests: each formula against hand-worked or independent values."""
import numpy as np
import pandas as pd
import pytest
from scipy.stats import chi2

from risk_engine.calc import (
    assess,
    christoffersen_independence,
    current_weights,
    evaluate_estimators,
    ewma_cov,
    ewma_variance,
    ledoit_wolf,
    portfolio_series,
    qlike,
    risk_contributions,
    rolling_volatility,
    sample_cov,
    select_history,
    total_returns,
)
from risk_engine.domain import Settings


def test_total_returns_only_for_consecutive_sessions():
    sessions = ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06"]
    prices = pd.DataFrame({1: [100.0, 110.0, np.nan, 99.0]}, index=sessions)
    r = total_returns(prices, sessions)
    assert r.loc["2025-01-02", 1] == pytest.approx(0.10)
    assert np.isnan(r.loc["2025-01-03", 1])  # missing price: no return
    assert np.isnan(r.loc["2025-01-06", 1])  # previous session missing: not bridged


def test_current_weights_from_quantities():
    q = pd.Series({1: 10, 2: 5})
    c = pd.Series({2: 200.0, 1: 100.0})  # different order on purpose
    w = current_weights(q, c)
    assert w[1] == pytest.approx(1000 / 2000) and w[2] == pytest.approx(1000 / 2000)
    assert w.sum() == pytest.approx(1.0)
    with pytest.raises(ValueError):
        current_weights(q, pd.Series({1: 100.0}))


def test_portfolio_series_matches_by_instrument_not_position():
    r = pd.DataFrame({1: [0.10], 2: [-0.02]}, index=["2025-01-02"])
    w = pd.Series({2: 0.75, 1: 0.25})
    assert portfolio_series(r, w).iloc[0] == pytest.approx(0.025 - 0.015)


def test_ewma_variance_hand_worked():
    r = pd.Series([0.01, -0.02, 0.03, 0.01, -0.01], index=list("abcde"))
    v = ewma_variance(r, lam=0.9, init_obs=2)
    v0 = (0.01**2 + 0.02**2) / 2
    assert np.isnan(v.iloc[0]) and v.iloc[1] == pytest.approx(v0)
    v1 = 0.9 * v0 + 0.1 * 0.03**2
    v2 = 0.9 * v1 + 0.1 * 0.01**2
    v3 = 0.9 * v2 + 0.1 * 0.01**2
    assert list(v.iloc[2:]) == pytest.approx([v1, v2, v3])


def test_rolling_volatility_uses_sample_sd():
    r = pd.Series([0.01, 0.03, 0.02], index=list("abc"))
    out = rolling_volatility(r, window=3)
    assert out.iloc[-1] == pytest.approx(np.std([0.01, 0.03, 0.02], ddof=1))
    assert np.isnan(out.iloc[0])


def test_qlike_hand_value():
    r = pd.Series([0.1, -0.2])
    v = pd.Series([0.01, 0.04])
    expected = np.mean([0.01 / 0.01 + np.log(0.01), 0.04 / 0.04 + np.log(0.04)])
    assert qlike(r, v) == pytest.approx(expected)


def test_christoffersen_hand_value_and_sparse_none():
    hits = pd.Series([0] * 20 + [1, 1, 0, 0, 0, 1, 1, 0] + [0] * 10)
    h = hits.to_numpy()
    prev, cur = h[:-1], h[1:]
    n = {(a, b): int(((prev == a) & (cur == b)).sum()) for a in (0, 1) for b in (0, 1)}
    pi01 = n[0, 1] / (n[0, 0] + n[0, 1])
    pi11 = n[1, 1] / (n[1, 0] + n[1, 1])
    pi = (n[0, 1] + n[1, 1]) / sum(n.values())
    ll0 = (n[0, 0] + n[1, 0]) * np.log(1 - pi) + (n[0, 1] + n[1, 1]) * np.log(pi)
    ll1 = (n[0, 0] * np.log(1 - pi01) + n[0, 1] * np.log(pi01)
           + n[1, 0] * np.log(1 - pi11) + n[1, 1] * np.log(pi11))
    expected = chi2.sf(-2 * (ll0 - ll1), 1)
    # 4 breaches < threshold of 5 -> not informative
    assert christoffersen_independence(hits) is None
    hits6 = pd.Series([0] * 20 + [1, 1, 0, 0, 0, 1, 1, 0, 0, 1, 0, 1] + [0] * 10)
    assert christoffersen_independence(hits6) is not None
    # the 4-breach case is only checked against the formula through a lowered threshold
    import risk_engine.calc.backtest as bt

    old = bt.MIN_BREACHES_FOR_INDEPENDENCE
    bt.MIN_BREACHES_FOR_INDEPENDENCE = 1
    try:
        assert christoffersen_independence(hits) == pytest.approx(expected)
    finally:
        bt.MIN_BREACHES_FOR_INDEPENDENCE = old


def test_select_history_blocks_gaps_and_short_history():
    idx = [f"2025-02-{d:02d}" for d in range(1, 13)]
    ok = pd.DataFrame({1: np.arange(12) * 0.001, 2: np.arange(12) * 0.002}, index=idx)
    assert select_history(ok, window=10).status == "ok"
    gap = ok.copy()
    gap.iloc[8, 0] = np.nan
    sel = select_history(gap, window=10)
    assert sel.status == "missing_return" and sel.reasons[0]["instrument_id"] == 1
    new_listing = ok.copy()
    new_listing.iloc[:5, 1] = np.nan
    assert select_history(new_listing, window=10).status == "insufficient_history"
    old_gap = ok.copy()
    old_gap.iloc[1, 0] = np.nan  # gap before the required window: history is truncated, not blocked
    sel = select_history(old_gap, window=10)
    assert sel.status == "ok" and len(sel.returns) == 10


def test_risk_contributions_sum_to_volatility():
    rng = np.random.default_rng(0)
    r = pd.DataFrame(rng.normal(0, 0.01, (300, 4)), columns=[1, 2, 3, 4])
    w = pd.Series([0.4, 0.3, 0.2, 0.1], index=r.columns)
    cov = sample_cov(r)
    c = risk_contributions(w, cov)
    assert c.sum() == pytest.approx(np.sqrt(w.to_numpy() @ cov @ w.to_numpy()))


def test_ledoit_wolf_shrinkage_and_rank():
    rng = np.random.default_rng(1)
    r = pd.DataFrame(rng.normal(0, 0.01, (60, 100)))  # rank-deficient sample covariance
    assert np.linalg.matrix_rank(sample_cov(r)) < 100
    lw, shrink = ledoit_wolf(r)
    assert 0 < shrink <= 1 and np.linalg.matrix_rank(lw) == 100
    assert np.all(np.linalg.eigvalsh(lw) > 0)


def test_ewma_cov_matches_recursion():
    rng = np.random.default_rng(2)
    r = pd.DataFrame(rng.normal(0, 0.01, (40, 3)))
    x = r.to_numpy()
    s = x[:10].T @ x[:10] / 10
    for row in x[10:]:
        s = 0.94 * s + 0.06 * np.outer(row, row)
    assert ewma_cov(r, 0.94, 10) == pytest.approx(s)


def test_evaluate_estimators_returns_scores():
    rng = np.random.default_rng(3)
    r = pd.DataFrame(rng.normal(0, 0.01, (200, 5)))
    w = pd.Series(np.full(5, 0.2))
    scores = evaluate_estimators(r, w, 60, {"sample": sample_cov, "lw": lambda d: ledoit_wolf(d)[0]},
                                 test_days=50)
    assert set(scores) == {"sample", "lw"} and all(np.isfinite(v) for v in scores.values())


def test_assess_rows_have_tail_counts_and_sparse_flags():
    rng = np.random.default_rng(4)
    idx = [f"d{i:04d}" for i in range(700)]
    r = pd.Series(rng.normal(0.0004, 0.01, 700), index=idx)
    s = Settings(window=250)
    a = assess(r, s)
    by = {(x["metric"], x["confidence"]): x for x in a.risk_rows}
    assert by[("var_hist", 0.95)]["observations"] == 250
    assert 8 <= by[("var_hist", 0.95)]["tail_count"] <= 16
    assert by[("cvar_hist", 0.99)]["status"] == "sparse_tail"  # ~2-3 tail points
    assert {b["model_version"] for b in a.backtest_rows} == {s.model_version, s.fhs_version}
    assert a.vol_eval_rows and all(np.isfinite(x["qlike"]) for x in a.vol_eval_rows)
    assert a.as_of_date == "d0699"
