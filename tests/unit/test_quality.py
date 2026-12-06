"""Quality rules: each rule fires on a crafted case and stays quiet on clean data."""
import numpy as np
import pandas as pd
import pytest

from risk_engine.domain import Settings, Severity
from risk_engine.pipeline.calendar import TradingCalendar
from risk_engine.quality import CheckContext, gate, resolve, run_rules

COLS = ["instrument_id", "trade_date", "close_source", "close_adj", "volume", "fetch_id"]
ACOLS = ["instrument_id", "ex_date", "type", "ratio", "cash_amount"]


def prices(iid, dates, closes, adj=None):
    adj = closes if adj is None else adj
    return pd.DataFrame({"instrument_id": iid, "trade_date": dates, "close_source": closes, "close_adj": adj,
                         "volume": 1000.0, "fetch_id": "f"})


def empty(cols):
    return pd.DataFrame({c: pd.Series(dtype="object") for c in cols})


def ctx(primary, baseline=None, reference=None, actions=None, baseline_actions=None, **kw):
    cal = TradingCalendar()
    base = baseline if baseline is not None else empty(COLS)
    c = CheckContext(
        settings=Settings(window=20), as_of=kw.pop("as_of", primary["trade_date"].max()), calendar=cal,
        held={1}, tracked={1, 2}, primary=primary, reference=reference if reference is not None else empty(COLS),
        baseline_primary=base, baseline_reference=empty(COLS),
        actions=actions if actions is not None else empty(ACOLS),
        baseline_actions=baseline_actions if baseline_actions is not None else empty(ACOLS),
        baseline_last={int(i): g["trade_date"].max() for i, g in base.groupby("instrument_id")}, full_history=set(), **kw)
    return c


DAYS = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2025-03-03", periods=30)]


def rule_ids(findings, sev=None):
    return sorted({f.rule_id for f in findings if sev is None or f.severity == sev})


def clean():
    rng = np.random.default_rng(0)
    c1 = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 30)))
    c2 = 50 * np.exp(np.cumsum(rng.normal(0, 0.01, 30)))
    return pd.concat([prices(1, DAYS, c1), prices(2, DAYS, c2)], ignore_index=True)


def test_clean_data_has_no_hold_or_block():
    findings, _ = run_rules(ctx(clean()))
    assert not [f for f in findings if f.severity >= Severity.HOLD]


def test_non_positive_price_blocks_and_cannot_be_accepted():
    p = clean()
    p.loc[5, "close_source"] = 0.0
    findings, _ = run_rules(ctx(p))
    blocked = [f for f in findings if f.rule_id == "non_positive_price"]
    assert blocked and blocked[0].severity == Severity.BLOCK
    res = resolve(blocked, {blocked[0].fingerprint: {"decision": "accept", "reason": "x", "actor": "me"}})
    assert res[0].status == "blocked"  # a decision cannot override BLOCK


def test_unexplained_move_and_action_explains_it():
    p = clean()
    p.loc[10, "close_adj"] = p.loc[9, "close_adj"] * 1.5
    p.loc[10, "close_source"] = p.loc[10, "close_adj"]
    findings, _ = run_rules(ctx(p))
    moves = [f for f in findings if f.rule_id == "unexplained_move"]
    assert len(moves) == 2 and moves[0].severity == Severity.HOLD  # up move and the reversal on day 11
    actions = pd.DataFrame([[1, DAYS[10], "split", 0.5, np.nan]], columns=ACOLS)
    findings, _ = run_rules(ctx(p, actions=actions))
    assert not [f for f in findings if f.rule_id == "unexplained_move" and f.trade_date == DAYS[10]]


def test_decision_persists_by_fingerprint_until_values_change():
    p = clean()
    p.loc[10, "close_adj"] = p.loc[9, "close_adj"] * 1.5
    findings, _ = run_rules(ctx(p))
    f = next(x for x in findings if x.rule_id == "unexplained_move" and x.trade_date == DAYS[10])
    decisions = {f.fingerprint: {"decision": "accept", "reason": "earnings", "actor": "me"}}
    assert gate(resolve(findings, decisions), {1})[0] == "awaiting_review"  # the reversal day still open
    p2 = p.copy()
    p2.loc[10, "close_adj"] *= 1.01  # observed value changed -> new fingerprint -> decision no longer applies
    findings2, _ = run_rules(ctx(p2))
    f2 = next(x for x in findings2 if x.rule_id == "unexplained_move" and x.trade_date == DAYS[10])
    assert f2.fingerprint != f.fingerprint


def test_missing_session_for_one_stock_but_market_gap_is_run_wide():
    p = clean()
    p = p[~((p["instrument_id"] == 1) & (p["trade_date"] == DAYS[7]))]
    findings, _ = run_rules(ctx(p))
    miss = [f for f in findings if f.rule_id == "missing_session"]
    assert [(f.instrument_id, f.trade_date) for f in miss] == [(1, DAYS[7])]
    q = clean()
    q = q[q["trade_date"] != DAYS[27]]  # nobody traded, and it is recent
    findings, _ = run_rules(ctx(q))
    mc = [f for f in findings if f.rule_id == "market_closed_candidate"]
    assert mc and mc[0].severity == Severity.HOLD and mc[0].instrument_id is None
    assert not [f for f in findings if f.rule_id == "missing_session"]
    assert gate(resolve(findings, {}), {1})[0] == "awaiting_review"  # run-wide finding gates every portfolio


def test_old_market_gap_becomes_automatic_holiday():
    q = clean()
    q = q[q["trade_date"] != DAYS[3]]
    c = ctx(q)
    findings, _ = run_rules(c)
    assert DAYS[3] in c.auto_non_sessions
    assert [f.severity for f in findings if f.rule_id == "market_closed_candidate"] == [Severity.INFO]


def test_source_mismatch_uses_split_factor():
    p = clean()
    acts = pd.DataFrame([[1, DAYS[20], "split", 2.0, np.nan]], columns=ACOLS)
    ref = prices(1, [DAYS[5]], [float(p.loc[5, "close_source"]) * 2.0])  # as-traded before the split
    findings, comp = run_rules(ctx(p, reference=ref, actions=acts))
    assert comp["outcome"].tolist() == ["match"] and comp["factor"].iloc[0] == 2.0
    assert not [f for f in findings if f.rule_id == "source_mismatch"]
    bad = prices(1, [DAYS[5]], [float(p.loc[5, "close_source"]) * 2.0 * 1.02])
    findings, comp = run_rules(ctx(p, reference=bad, actions=acts))
    assert comp["outcome"].tolist() == ["mismatch"]
    assert [f.severity for f in findings if f.rule_id == "source_mismatch"] == [Severity.HOLD]
    c = ctx(p, reference=bad, actions=acts)
    c.settings = Settings(window=20, reference_policy="warn")
    findings, _ = run_rules(c)
    assert [f.severity for f in findings if f.rule_id == "source_mismatch"] == [Severity.WARN]


def test_revision_of_accepted_history_without_action_is_held():
    base = clean()
    new = base.iloc[:20].copy()
    new.loc[3, "close_adj"] *= 1.03
    findings, _ = run_rules(ctx(new, baseline=base, as_of=DAYS[29]))
    rev = [f for f in findings if f.rule_id == "revision"]
    assert len(rev) == 1 and rev[0].severity == Severity.HOLD and rev[0].detail["field"] == "close_adj"


def test_stale_price_warns_only():
    p = clean()
    idx = p[p["instrument_id"] == 2].index[-5:]
    flat = float(p.loc[idx[0] - 1, "close_source"])  # flat at the previous close: stale, not a jump
    p.loc[idx, "close_source"] = flat
    p.loc[idx, "close_adj"] = flat
    findings, _ = run_rules(ctx(p))
    stale = [f for f in findings if f.rule_id == "stale_price"]
    assert stale and stale[0].severity == Severity.WARN and gate(resolve(findings, {}), {2})[0] == "passed"


def test_actions_missing_and_isin_mismatch_hold():
    findings, _ = run_rules(ctx(clean(), actions_present=False, instrument_isin={1: "INE1"}, reference_isin={1: "INE2"}))
    assert {"actions_missing", "isin_mismatch"} <= set(rule_ids(findings, Severity.HOLD))


def test_findings_scoped_to_other_instruments_do_not_gate_a_portfolio():
    p = clean()
    p = p[~((p["instrument_id"] == 2) & (p["trade_date"] == DAYS[7]))]
    findings, _ = run_rules(ctx(p))
    res = resolve(findings, {})
    assert gate(res, {1})[0] == "passed" and gate(res, {2})[0] == "awaiting_review"
