import pandas as pd

from risk_engine.sources.action_corrections import (
    YAHOO_SPLIT_CORRECTIONS,
    SplitCorrection,
    apply_split_corrections,
)

COLS = ["symbol", "ex_date", "type", "ratio", "cash_amount"]


def _actions(*rows):
    return pd.DataFrame(list(rows), columns=COLS)


def test_bajfinance_combined_split_bonus_is_corrected_to_ten():
    acts = _actions(("BAJFINANCE.NS", "2025-06-16", "split", 2.0, float("nan")),
                    ("BAJFINANCE.NS", "2025-06-16", "dividend", float("nan"), 4.0))
    out, applied, stale = apply_split_corrections(acts)
    assert out.loc[out["type"] == "split", "ratio"].tolist() == [10.0]
    assert out.loc[out["type"] == "dividend", "cash_amount"].tolist() == [4.0]
    assert applied == [{"symbol": "BAJFINANCE.NS", "ex_date": "2025-06-16", "source_ratio": 2.0, "ratio": 10.0}]
    assert stale == []
    assert acts["ratio"].iloc[0] == 2.0  # input not mutated


def test_correction_does_not_apply_once_yahoo_fixes_its_data():
    acts = _actions(("BAJFINANCE.NS", "2025-06-16", "split", 10.0, float("nan")))
    out, applied, stale = apply_split_corrections(acts)
    assert out["ratio"].tolist() == [10.0]
    assert applied == []
    assert stale == [{"symbol": "BAJFINANCE.NS", "ex_date": "2025-06-16", "expected_source_ratio": 2.0,
                      "reported_ratio": 10.0}]


def test_other_symbols_and_dates_pass_through():
    acts = _actions(("RELIANCE.NS", "2024-10-28", "split", 2.0, float("nan")),
                    ("BAJFINANCE.NS", "2016-09-08", "split", 5.0, float("nan")))
    out, applied, stale = apply_split_corrections(acts)
    pd.testing.assert_frame_equal(out, acts)
    assert applied == stale == []


def test_empty_actions():
    acts = _actions()
    out, applied, stale = apply_split_corrections(acts)
    assert out.empty and applied == stale == []


def test_custom_corrections_table():
    acts = _actions(("X.NS", "2026-01-02", "split", 3.0, float("nan")))
    fix = (SplitCorrection("X.NS", "2026-01-02", 3.0, 6.0, "test"),)
    out, applied, _ = apply_split_corrections(acts, fix)
    assert out["ratio"].tolist() == [6.0] and len(applied) == 1


def test_every_correction_records_evidence_and_changes_the_ratio():
    for c in YAHOO_SPLIT_CORRECTIONS:
        assert c.evidence and c.true_ratio != c.source_ratio and c.true_ratio > 0
