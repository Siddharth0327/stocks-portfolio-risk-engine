"""Pure shaping helpers behind the dashboard."""
import pandas as pd
import pytest

from risk_engine.domain import ValidationFailed
from risk_engine.ui import view


def test_parse_holdings_text_accepts_common_separators_and_comments():
    text = "reliance, 10\nTCS\t5\n# a comment\n\nM&M: 3  # trailing\nBAJAJ-AUTO 2"
    assert view.parse_holdings_text(text) == {"RELIANCE": 10, "TCS": 5, "M&M": 3, "BAJAJ-AUTO": 2}


@pytest.mark.parametrize("text", ["", "AAA", "AAA, -1", "AAA, 1.5", "AAA, 1\naaa, 2", "TOO LONG NAME, 1"])
def test_parse_holdings_text_rejects_bad_input(text):
    with pytest.raises(ValidationFailed):
        view.parse_holdings_text(text)


def test_parse_holdings_csv_any_column_order_and_bom():
    payload = "﻿Qty,Symbol\n10,aaa\n5,BBB\n".encode()
    assert view.parse_holdings_csv(payload) == {"AAA": 10, "BBB": 5}
    with pytest.raises(ValidationFailed, match="columns"):
        view.parse_holdings_csv(b"ticker,amount\nAAA,1\n")
    with pytest.raises(ValidationFailed, match="1 MB"):
        view.parse_holdings_csv(b"x" * 1_000_001)


def test_holdings_from_editor_skips_blank_rows_and_rejects_fractions():
    df = pd.DataFrame({"symbol": ["AAA", None, "bbb"], "quantity": [3, None, 4]})
    assert view.holdings_from_editor(df) == {"AAA": 3, "BBB": 4}
    with pytest.raises(ValidationFailed, match="whole number"):
        view.holdings_from_editor(pd.DataFrame({"symbol": ["AAA"], "quantity": [1.5]}))
    with pytest.raises(ValidationFailed, match="whole number"):
        view.holdings_from_editor(pd.DataFrame({"symbol": ["AAA"], "quantity": [None]}))


ROWS = [
    {"metric": "var_hist", "confidence": 0.95, "value": 0.021, "tail_count": 13, "observations": 250,
     "model_version": "m", "status": "live"},
    {"metric": "var_hist", "confidence": 0.99, "value": 0.034, "tail_count": 3, "observations": 250,
     "model_version": "m", "status": "live"},
    {"metric": "cvar_hist", "confidence": 0.95, "value": 0.029, "tail_count": 13, "observations": 250,
     "model_version": "m", "status": "live"},
    {"metric": "vol_ewma_ann", "confidence": None, "value": 0.18, "tail_count": None, "observations": 900,
     "model_version": "m", "status": "live"},
]


def test_headline_picks_var_es_and_vol_with_evidence():
    tiles = view.headline(ROWS)
    assert [t["label"] for t in tiles] == ["1-day VaR 95%", "1-day VaR 99%", "1-day expected shortfall 95%",
                                           "Volatility (EWMA, annualised)"]
    assert tiles[0]["value"] == 0.021 and "250 observations, 13 tail days" in tiles[0]["help"]
    assert view.headline([]) == []


def test_risk_table_labels_and_keeps_full_precision():
    t = view.risk_table(ROWS)
    assert list(t["Measure"])[:2] == ["VaR, historical", "VaR, historical"]
    assert list(t["Confidence"]) == ["95%", "99%", "95%", ""]
    assert t["Value"].iloc[0] == 0.021  # rounding is for display only
    assert view.risk_table([]).empty


def test_compare_risk_matches_on_metric_confidence_and_model():
    proposed = [{**r, "value": r["value"] * 2} for r in ROWS] + [
        {"metric": "var_fhs", "confidence": 0.95, "value": 0.02, "model_version": "fhs"}]
    c = view.compare_risk(ROWS, proposed)
    assert c["Change"].iloc[0] == pytest.approx(0.021)
    assert pd.isna(c["Current"].iloc[-1]) and pd.isna(c["Change"].iloc[-1])
    assert view.compare_risk(None, ROWS)["Current"].isna().all()


def test_weights_and_series_and_money():
    w = view.weights_frame({"1": 0.25, "2": 0.75, "9": 0.0}, {1: "AAA", 2: "BBB"})
    assert list(w["symbol"]) == ["BBB", "AAA", "#9"]
    s = view.cumulative_series({"2026-01-02": 0.1, "2026-01-01": 0.0})
    assert list(s["Growth of 1"]) == pytest.approx([1.0, 1.1])
    assert view.cumulative_series({}).empty
    assert view.money(0.02, 1_000_000) == "₹20,000" and view.money(None, 1.0) == ""


def test_finding_helpers():
    f = {"severity": "HOLD", "rule": "unexplained_move", "canonical_symbol": "BBB", "trade_date": "2026-12-04",
         "decision": None}
    assert view.finding_summary(f) == "HOLD · unexplained_move · BBB 2026-12-04"
    assert view.needs_decision(f) and not view.needs_decision({**f, "decision": "accept"})
    assert not view.needs_decision({**f, "severity": "BLOCK"})
    ev = view.finding_evidence({"yahoo_close": 101.123456789, "nse_close": 100.0, "extra": {"a": 1}})
    assert dict(zip(ev["Field"], ev["Value"], strict=True))["yahoo close"] == "101.123"
