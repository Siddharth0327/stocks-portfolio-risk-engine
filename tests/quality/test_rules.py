import pandas as pd
import pytest

from risk_engine.domain.types import Severity
from risk_engine.quality import rules
from risk_engine.quality.findings import (CheckContext, Finding, record_decision, unresolved)
from risk_engine.sources.base import ACTION_COLUMNS, PRICE_COLUMNS
from risk_engine.storage.sqlite import open_control_db


def prices(rows):
    return pd.DataFrame(rows, columns=["symbol", "trade_date", "close_source", "close_adj"]).assign(
        source="yahoo", volume=1.0, fetch_id="f")[PRICE_COLUMNS]


def ctx(p, actions=None, reference=None, held=("A",), dates=("2026-11-20",), settings=None):
    a = actions if actions is not None else pd.DataFrame(columns=ACTION_COLUMNS)
    return CheckContext(p, a, reference, frozenset(held), tuple(dates), settings or {})


def ref(rows):
    return pd.DataFrame(rows, columns=["symbol", "trade_date", "close_source"])


def test_non_positive_and_duplicates_block():
    p = prices([("A", "2026-11-20", 0.0, 1.0), ("B", "2026-11-20", 5, 5), ("B", "2026-11-20", 5, 5)])
    f = rules.run_rules(ctx(p, held=()), [rules.NonPositivePrice(), rules.DuplicateKey()])
    assert {(x.rule_id, x.symbol) for x in f} == {("non_positive_price", "A"), ("duplicate_key", "B")}
    assert all(x.severity is Severity.BLOCK for x in f)


def test_missing_price_blocks_held_but_only_warns_for_others():
    p = prices([("B", "2026-11-19", 5, 5)])
    f = {x.symbol: x.severity for x in rules.MissingLatestPrice().evaluate(ctx(p, held=("A",)))}
    assert f == {"A": Severity.BLOCK, "B": Severity.WARN}


def test_unexplained_move_held_but_split_day_explained():
    p = prices([("A", "2026-11-19", 100, 100), ("A", "2026-11-20", 50, 50)])
    f = rules.UnexplainedMove().evaluate(ctx(p))
    assert len(f) == 1 and f[0].severity is Severity.HOLD
    act = pd.DataFrame([("A", "2026-11-20", "split", "yahoo", 2.0, None)], columns=ACTION_COLUMNS)
    assert rules.UnexplainedMove().evaluate(ctx(p, act)) == []


def test_unchanged_price_warns():
    p = prices([("A", f"2026-11-{d}", 10, 10) for d in range(10, 16)])
    [f] = rules.UnchangedPrice().evaluate(ctx(p))
    assert f.severity is Severity.WARN and f.observed["sessions"] == 6


def test_mismatch_within_tolerance_passes_and_beyond_holds():
    p = prices([("A", "2026-11-20", 100.0, 100.0)])
    assert rules.SourceMismatch().evaluate(ctx(p, reference=ref([("A", "2026-11-20", 100.3)]))) == []
    [f] = rules.SourceMismatch().evaluate(ctx(p, reference=ref([("A", "2026-11-20", 102.0)])))
    assert f.severity is Severity.HOLD and f.observed["reference"] == 102.0


def test_mismatch_undoes_later_split_before_comparing():
    # primary restated old close (50) for a later 2:1 split; reference holds the original (100)
    p = prices([("A", "2026-11-18", 50.0, 50.0)])
    act = pd.DataFrame([("A", "2026-11-19", "split", "yahoo", 2.0, None)], columns=ACTION_COLUMNS)
    c = ctx(p, act, ref([("A", "2026-11-18", 100.0)]), dates=("2026-11-18",))
    assert rules.SourceMismatch().evaluate(c) == []
    c2 = ctx(p, None, ref([("A", "2026-11-18", 100.0)]), dates=("2026-11-18",))  # split unknown
    assert len(rules.SourceMismatch().evaluate(c2)) == 1


def test_reference_unavailable_or_missing_stock_holds():
    p = prices([("A", "2026-11-20", 100.0, 100.0)])
    [f] = rules.SourceMismatch().evaluate(ctx(p, reference=None))
    assert f.rule_id == "not_cross_checked" and f.severity is Severity.HOLD
    [g] = rules.SourceMismatch().evaluate(ctx(p, reference=ref([("Z", "2026-11-20", 1.0)])))
    assert g.rule_id == "reference_missing"


def test_fingerprint_stable_and_value_sensitive():
    a = Finding("r", 1, Severity.HOLD, "A", "d", {"move": 0.3})
    assert a.fingerprint == Finding("r", 1, Severity.HOLD, "A", "d", {"move": 0.3}).fingerprint
    assert a.fingerprint != Finding("r", 1, Severity.HOLD, "A", "d", {"move": 0.31}).fingerprint
    assert a.fingerprint != Finding("r", 2, Severity.HOLD, "A", "d", {"move": 0.3}).fingerprint


def test_decisions_persist_and_change_with_observed_values(tmp_path):
    conn = open_control_db(tmp_path / "c.db")
    hold = Finding("unexplained_move", 1, Severity.HOLD, "A", "d", {"move": 0.3})
    assert unresolved(conn, [hold]) == [hold]          # re-raised until decided
    record_decision(conn, hold, "accept", "real earnings jump", "me")
    assert unresolved(conn, [hold]) == []              # not asked again
    changed = Finding("unexplained_move", 1, Severity.HOLD, "A", "d", {"move": 0.35})
    assert unresolved(conn, [changed]) == [changed]    # new values -> new question
    record_decision(conn, hold, "reject", "on reflection, bad data", "me")
    assert unresolved(conn, [hold]) == [hold]          # latest decision wins
    assert conn.execute("SELECT count(*) FROM audit_log WHERE action LIKE 'finding.%'").fetchone()[0] == 2


def test_block_cannot_be_accepted_and_reason_required(tmp_path):
    conn = open_control_db(tmp_path / "c.db")
    block = Finding("non_positive_price", 1, Severity.BLOCK, "A", "d")
    with pytest.raises(PermissionError):
        record_decision(conn, block, "accept", "ok", "me")
    with pytest.raises(ValueError):
        record_decision(conn, Finding("r", 1, Severity.HOLD, "A", "d"), "accept", "  ", "me")
    assert unresolved(conn, [block]) == [block]
    assert unresolved(conn, [Finding("r", 1, Severity.WARN, "A", "d")]) == []
