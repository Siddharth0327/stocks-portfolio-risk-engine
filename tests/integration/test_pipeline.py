"""End-to-end pipeline tests on the synthetic market. Real code paths, real files, real SQLite."""
import json

import numpy as np
import pandas as pd
import pytest
from conftest import SYMS, TODAY

from risk_engine.calc.var import historical_var
from risk_engine.domain import AuthRequired, StaleVersion, Transient, ValidationFailed
from risk_engine.pipeline import Env, execute_run, queue
from risk_engine.pipeline import runner as runner_mod
from risk_engine.services import commands, queries
from risk_engine.sources.synthetic import SyntheticWorld
from risk_engine.storage import DataDir, DatasetStore, open_db, repo


def run(env, as_of=TODAY, mode="normal"):
    rid, _ = queue.enqueue(env.conn, "manual", as_of, mode, dedupe_key=f"t:{mode}:{as_of}:{np.random.random()}")
    assert queue.claim_next(env.conn, "test") == rid
    return rid, execute_run(env, rid)


def two_portfolios(env):
    a = commands.create_portfolio(env.conn, "Core", {"AAA": 100, "BBB": 50})
    b = commands.create_portfolio(env.conn, "Solo", {"CCC": 10})
    return a, b


def outcome(env, rid, pid):
    row = env.conn.execute("SELECT state, detail_json FROM portfolio_outcomes WHERE run_id=? AND portfolio_id=?", (rid, pid)).fetchone()
    return row["state"], json.loads(row["detail_json"])


def expected_var(world, holdings, as_of, window=250, conf=0.95):
    sessions = world.sessions(None, as_of)
    adj = pd.DataFrame({s: world.adj_close(s).loc[sessions] for s in holdings})
    r = adj.pct_change().dropna()
    q = pd.Series(holdings, dtype=float)
    latest = pd.Series({s: world.close(s)[as_of] for s in holdings})
    w = q * latest / (q * latest).sum()
    return historical_var((r * w).sum(axis=1).iloc[-window:], conf)


def risk(body, metric, conf=None):
    return next(r for r in body["risk"] if r["metric"] == metric and r["confidence"] == conf)


# ---- the happy path -------------------------------------------------------------
def test_first_run_publishes_and_matches_independent_calculation(env, world):
    a, b = two_portfolios(env)
    rid, state = run(env)
    assert state == "completed"
    assert outcome(env, rid, a)[0] == "published" and outcome(env, rid, b)[0] == "published"
    body = queries.published_result(env.conn, env.dir, a)
    assert body["meta"]["as_of_date"] == TODAY and body["meta"]["code_commit"] == "test"
    got = risk(body, "var_hist", 0.95)["value"]
    assert got == pytest.approx(expected_var(world, {"AAA": 100, "BBB": 50}, TODAY), rel=1e-12)
    assert risk(body, "var_hist", 0.95)["observations"] == 250
    assert sum(body["weights"].values()) == pytest.approx(1.0)
    assert repo.accepted_version(env.conn) == env.conn.execute("SELECT data_version FROM runs WHERE run_id=?", (rid,)).fetchone()[0]
    DatasetStore(env.dir).verify_manifest(DatasetStore(env.dir).load_manifest(repo.accepted_version(env.conn)))


def test_second_day_is_incremental_and_rewrites_only_the_current_year(env, world):
    two_portfolios(env)
    run(env)
    store = DatasetStore(env.dir)
    before = {r["year"]: r["path"] for r in store.load_manifest(repo.accepted_version(env.conn))["tables"]["prices"]}
    calls = world.calls
    world.today = "2026-12-07"
    rid, state = run(env, "2026-12-07")
    assert state == "completed"
    after = {r["year"]: r["path"] for r in store.load_manifest(repo.accepted_version(env.conn))["tables"]["prices"]}
    assert after["2026"] != before["2026"]
    assert all(after[y] == before[y] for y in before if y != "2026")  # older partitions reused by reference
    assert world.calls - calls <= 2  # incremental window, not full history


def test_independent_environments_agree_on_values_and_risk(tmp_path):
    """Same market, two separate data directories: identical prices and identical risk numbers.

    (Data *versions* differ because each row records the time-stamped id of the raw file it came from;
    identical raw inputs give identical versions, which the resume test below checks.)
    """
    outs = []
    for name in ("a", "b"):
        w = SyntheticWorld(SYMS, start="2022-01-03", today=TODAY)
        d = DataDir.open(tmp_path / name, allow_in_repo=True)
        conn = open_db(d.control_db, d.backups)
        e = Env.create(d, conn, w.yahoo_adapter, sleep=lambda s: None, code_commit="x")
        pid = commands.create_portfolio(conn, "P", {"AAA": 10, "CCC": 4})
        run(e)
        store = DatasetStore(d)
        px = store.read(store.load_manifest(repo.accepted_version(conn)), "prices").drop(columns="fetch_id")
        outs.append((px.sort_values(["instrument_id", "trade_date"]).reset_index(drop=True),
                     risk(queries.published_result(conn, d, pid), "cvar_hist", 0.95)["value"]))
    pd.testing.assert_frame_equal(outs[0][0], outs[1][0])
    assert outs[0][1] == outs[1][1]


def test_what_if_uses_same_code_path_as_the_daily_run(env):
    a, _ = two_portfolios(env)
    run(env)
    comp, version = commands.what_if(env.conn, env.dir, {"AAA": 100, "BBB": 50})
    body = queries.published_result(env.conn, env.dir, a)
    live = {(r["metric"], r["confidence"]): r["value"] for r in body["risk"]}
    for r in comp.assessment.risk_rows:
        assert live[(r["metric"], r["confidence"])] == pytest.approx(r["value"], rel=1e-12)
    with pytest.raises(ValidationFailed):
        commands.what_if(env.conn, env.dir, {"ZZZ": 1})


# ---- failure, retry, resume ---------------------------------------------------------
def test_source_outage_fails_the_run_and_keeps_the_last_good_publication(env, world):
    a, _ = two_portfolios(env)
    first, _ = run(env)
    world.today = "2026-12-07"
    world.fail_next = [Transient("down")] * 10
    rid, state = run(env, "2026-12-07")
    assert state == "failed"
    row = env.conn.execute("SELECT error_code FROM runs WHERE run_id=?", (rid,)).fetchone()
    assert row[0] == "Transient"
    assert repo.current_publication(env.conn, a)["run_id"] == first  # unchanged
    world.fail_next = []
    rid2, state2 = run(env, "2026-12-07")
    assert state2 == "completed" and repo.current_publication(env.conn, a)["run_id"] == rid2


def test_auth_error_is_not_retried(env, world):
    two_portfolios(env)
    world.fail_next = [AuthRequired("login")]
    _, state = run(env)
    assert state == "failed" and world.calls == 1


def test_resume_reuses_fetched_data_after_a_later_stage_fails(env, world, monkeypatch):
    two_portfolios(env)
    real = runner_mod.stage_verify
    monkeypatch.setattr(runner_mod, "stage_verify", lambda e, s: (_ for _ in ()).throw(RuntimeError("boom")))
    _, state = run(env)
    assert state == "failed"
    calls = world.calls
    first_dv = json.loads(env.conn.execute("SELECT output_ref FROM run_steps WHERE step='candidate' AND state='ok'").fetchone()[0])["data_version"]
    monkeypatch.setattr(runner_mod, "stage_verify", real)
    rid, state = run(env)
    assert state == "completed"
    assert world.calls == calls  # fetch was reused, not repeated
    assert env.conn.execute("SELECT data_version FROM runs WHERE run_id=?", (rid,)).fetchone()[0] == first_dv  # same raw -> same version
    assert env.conn.execute("SELECT reused FROM run_steps WHERE run_id=? AND step='fetch'", (rid,)).fetchone()[0] == 1


def test_cancellation_stops_the_run_and_publishes_nothing(env):
    a, _ = two_portfolios(env)
    rid, _ = queue.enqueue(env.conn, "manual", TODAY)
    queue.claim_next(env.conn)
    commands.cancel_run(env.conn, rid)
    assert execute_run(env, rid) == "cancelled"
    assert repo.current_publication(env.conn, a) is None and repo.accepted_version(env.conn) is None


def test_corporate_action_discovered_later_restates_history_without_a_false_alarm(tmp_path):
    w = SyntheticWorld(SYMS, start="2022-01-03", today="2026-11-27", splits={"AAA": [("2026-12-01", 2.0)]},
                       dividends={"BBB": [("2026-12-02", 3.0)]})
    d = DataDir.open(tmp_path / "d", allow_in_repo=True)
    conn = open_db(d.control_db, d.backups)
    e = Env.create(d, conn, w.yahoo_adapter, sleep=lambda s: None, code_commit="x")
    a = commands.create_portfolio(conn, "P", {"AAA": 100, "BBB": 50})
    run(e, "2026-11-27")
    w.today = TODAY  # the split and the dividend are now visible at the source
    rid, state = run(e, TODAY)
    assert state == "completed"
    steps = json.loads(conn.execute("SELECT output_ref FROM run_steps WHERE run_id=? AND step='fetch'", (rid,)).fetchone()[0])
    assert len(steps["restated"]) == 2  # both stocks re-fetched in full
    rules = {r["rule"]: r["severity"] for r in conn.execute("SELECT rule, severity FROM quality_findings WHERE run_id=?", (rid,))}
    assert rules.get("history_restated") == "INFO" and "revision" not in rules and "unexplained_move" not in rules
    assert outcome_state(conn, rid, a) == "published"
    store = DatasetStore(d)
    prices = store.read(store.load_manifest(repo.accepted_version(conn)), "prices", where="source='yahoo'")
    iid = conn.execute("SELECT instrument_id FROM instruments WHERE canonical_symbol='AAA'").fetchone()[0]
    old = prices[(prices.instrument_id == iid) & (prices.trade_date == "2026-11-20")]["close_source"].iloc[0]
    assert old == pytest.approx(w.as_traded("AAA")["2026-11-20"] / 2)  # Yahoo-style back-adjusted close, stored as received


def outcome_state(conn, rid, pid):
    return conn.execute("SELECT state FROM portfolio_outcomes WHERE run_id=? AND portfolio_id=?", (rid, pid)).fetchone()[0]


# ---- human-in-the-loop controls -----------------------------------------------------------
def shocked_world(tmp_path, symbols_shock=("BBB", "2026-12-04", 1.5)):
    w = SyntheticWorld(SYMS, start="2022-01-03", today=TODAY)
    w.shocks = {symbols_shock[0]: [(symbols_shock[1], symbols_shock[2])]}
    d = DataDir.open(tmp_path / "d", allow_in_repo=True)
    conn = open_db(d.control_db, d.backups)
    return w, d, conn, Env.create(d, conn, w.yahoo_adapter, sleep=lambda s: None, code_commit="x")


def test_unexplained_move_holds_only_the_affected_portfolio_until_accepted(tmp_path):
    w, d, conn, e = shocked_world(tmp_path)
    core = commands.create_portfolio(conn, "Core", {"AAA": 100, "BBB": 50})
    solo = commands.create_portfolio(conn, "Solo", {"CCC": 10})
    rid, state = run(e)
    assert state == "completed"
    assert outcome_state(conn, rid, solo) == "published"
    assert outcome_state(conn, rid, core) == "awaiting_review"
    assert repo.accepted_version(conn) is None  # baseline does not advance over an open finding
    q = queries.review_queue(conn)
    assert [f["rule"] for f in q] == ["unexplained_move"] and q[0]["canonical_symbol"] == "BBB"
    commands.decide_finding(conn, q[0]["fingerprint"], "accept", "results announcement", actor="sidd")
    rid2, state2 = run(e)
    assert state2 == "completed" and outcome_state(conn, rid2, core) == "published"
    assert repo.accepted_version(conn) is not None
    ev = [r["action"] for r in conn.execute("SELECT action FROM audit_events")]
    assert "finding_accept" in ev and "run_completed" in ev


def test_rejecting_a_value_withholds_it_and_blocks_the_portfolio(tmp_path):
    w, d, conn, e = shocked_world(tmp_path)
    core = commands.create_portfolio(conn, "Core", {"AAA": 100, "BBB": 50})
    run(e)
    f = queries.review_queue(conn)[0]
    commands.decide_finding(conn, f["fingerprint"], "reject", "bad tick", actor="sidd")
    rid, _ = run(e)
    state, detail = outcome(e, rid, core)
    assert state in ("blocked", "awaiting_review")  # the withheld row now shows up as a missing session
    assert repo.current_publication(conn, core) is None


def test_block_findings_cannot_be_decided(env, world):
    two_portfolios(env)
    run(env)
    row = env.conn.execute("SELECT run_id FROM runs LIMIT 1").fetchone()
    env.conn.execute("INSERT INTO quality_findings(run_id, fingerprint, rule, severity, detail_json) VALUES (?,?,?,?,?)",
                     (row[0], "fp-block", "non_positive_price", "BLOCK", "{}"))
    with pytest.raises(ValidationFailed, match="cannot be accepted"):
        commands.decide_finding(env.conn, "fp-block", "accept", "please", actor="x")
    with pytest.raises(ValidationFailed):
        commands.decide_finding(env.conn, "fp-block", "accept", "", actor="x")


def test_missing_price_for_one_stock_blocks_that_portfolio_only(env, world):
    a, b = two_portfolios(env)
    world.omit = {("BBB", "2026-12-02")}
    rid, _ = run(env)
    assert outcome(env, rid, a)[0] == "awaiting_review" and outcome(env, rid, b)[0] == "published"
    assert any(r["rule"] == "missing_session" for r in outcome(env, rid, a)[1]["reasons"])


def test_recent_market_wide_gap_needs_confirmation_and_then_becomes_a_holiday(env, world):
    a, b = two_portfolios(env)
    world.omit = {(s, "2026-12-02") for s in SYMS}
    rid, _ = run(env)
    assert outcome(env, rid, a)[0] == "awaiting_review" and outcome(env, rid, b)[0] == "awaiting_review"
    commands.confirm_market_closed(env.conn, "2026-12-02", "state holiday declared", actor="sidd")
    rid2, _ = run(env)
    assert outcome(env, rid2, a)[0] == "published" and outcome(env, rid2, b)[0] == "published"


def test_manual_approval_mode_and_stale_holdings(env):
    a, _ = two_portfolios(env)
    v, _s = repo.get_settings(env.conn)
    commands.update_settings(env.conn, {"manual_approval": True}, v)
    rid, _ = run(env)
    assert outcome(env, rid, a)[0] == "passed" and repo.current_publication(env.conn, a) is None
    assert [x["portfolio_id"] for x in queries.awaiting_approval(env.conn)][0] in (a, a + 1)
    commands.set_holdings(env.conn, a, {"AAA": 1}, 1)  # holdings change after the result was computed
    with pytest.raises(ValidationFailed):
        commands.approve_publication(env.conn, a, rid)
    rid2, _ = run(env)
    commands.approve_publication(env.conn, a, rid2)
    assert repo.current_publication(env.conn, a)["run_id"] == rid2


def test_rollback_repoints_without_deleting_history(env, world):
    a, _ = two_portfolios(env)
    r1, _ = run(env)
    world.today = "2026-12-07"
    r2, _ = run(env, "2026-12-07")
    pubs = queries.publications(env.conn, a)
    first = min(pubs, key=lambda p: p["publication_id"])
    commands.rollback(env.conn, a, first["publication_id"], "bad data day", actor="sidd")
    assert repo.current_publication(env.conn, a)["run_id"] == r1
    assert len(queries.publications(env.conn, a)) == 3 and r2 in {p["run_id"] for p in queries.publications(env.conn, a)}


def test_reference_source_match_and_mismatch(env, world):
    a, _ = two_portfolios(env)
    commands.import_bhavcopy(env.conn, env.dir, "cm03DEC2026bhav.csv", world.bhavcopy_csv("2026-12-03"))
    rid, _ = run(env)
    assert outcome(env, rid, a)[0] == "published"
    cmp = queries.comparisons(env.conn, env.dir)
    assert len(cmp) == 3 and set(cmp["outcome"]) == {"match"}  # AAA, BBB, CCC are tracked; DDD is not held
    world.override_close = {("AAA", "2026-12-04"): float(world.as_traded("AAA")["2026-12-04"]) * 1.03}
    commands.import_bhavcopy(env.conn, env.dir, "cm04DEC2026bhav.csv", world.bhavcopy_csv("2026-12-04", "udiff"))
    rid2, _ = run(env)
    assert outcome(env, rid2, a)[0] == "awaiting_review"
    assert any(r["rule"] == "source_mismatch" for r in outcome(env, rid2, a)[1]["reasons"])


def test_bad_imports_are_rejected_and_duplicates_detected(env, world):
    with pytest.raises(ValidationFailed):
        commands.import_bhavcopy(env.conn, env.dir, "x.csv", b"hello,world\n1,2\n")
    csv = world.bhavcopy_csv("2026-12-03")
    first = commands.import_bhavcopy(env.conn, env.dir, "a.csv", csv)
    again = commands.import_bhavcopy(env.conn, env.dir, "a.csv", csv)
    assert not first["duplicate"] and again["duplicate"] and first["fetch_id"] == again["fetch_id"]


def test_optimistic_versions_reject_stale_edits(env):
    a, _ = two_portfolios(env)
    commands.set_holdings(env.conn, a, {"AAA": 5}, 1)
    with pytest.raises(StaleVersion):
        commands.set_holdings(env.conn, a, {"AAA": 6}, 1)
    v, _s = repo.get_settings(env.conn)
    commands.update_settings(env.conn, {"window": 120}, v)
    with pytest.raises(StaleVersion):
        commands.update_settings(env.conn, {"window": 130}, v)
    with pytest.raises(ValidationFailed):
        commands.update_settings(env.conn, {"window": 5}, v + 1)
    for bad in ({}, {"AAA": 0}, {"AAA": -3}, {"AAA": 1.5}, {"bad symbol!": 1}, {"AAA": True}):
        with pytest.raises(ValidationFailed):
            commands.validate_holdings(bad)


# ---- queue, worker, schedule ---------------------------------------------------------------
def test_queue_coalesces_and_enforces_one_running(env):
    r1, c1 = queue.enqueue(env.conn, "manual", TODAY, dedupe_key="k")
    r2, c2 = queue.enqueue(env.conn, "manual", TODAY, dedupe_key="k")
    assert r1 == r2 and c1 and not c2
    other, _ = queue.enqueue(env.conn, "manual", "2026-12-03", dedupe_key="k2")
    assert queue.claim_next(env.conn) == r1
    assert queue.claim_next(env.conn) is None  # one run at a time
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        env.conn.execute("UPDATE runs SET state='running' WHERE run_id=?", (other,))


def test_crash_recovery_marks_failed_and_queues_a_retry(env):
    rid, _ = queue.enqueue(env.conn, "manual", TODAY)
    queue.claim_next(env.conn)
    recovered = queue.recover_stale(env.conn)
    row = env.conn.execute("SELECT state, error_code FROM runs WHERE run_id=?", (rid,)).fetchone()
    assert (row[0], row[1]) == ("failed", "worker_crashed") and len(recovered) == 1
    assert env.conn.execute("SELECT state, parent_run_id FROM runs WHERE run_id=?", (recovered[0],)).fetchone()[1] == rid


def test_only_one_worker_can_hold_the_lock(env):
    with queue.worker_lock(env.dir):
        with pytest.raises(queue.WorkerAlreadyRunning):
            with queue.worker_lock(env.dir):
                pass
    with queue.worker_lock(env.dir):  # released afterwards
        pass


def test_schedule_runs_once_catches_up_and_respects_pause(env):
    from datetime import UTC, datetime

    from risk_engine.pipeline import worker
    two_portfolios(env)
    before = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)  # 15:30 IST, before 20:00
    after = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)  # 21:30 IST
    assert queue.due_scheduled(env.conn, env.dir, before) == "2026-12-03"
    assert queue.due_scheduled(env.conn, env.dir, after) == "2026-12-04"
    sunday = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    assert queue.due_scheduled(env.conn, env.dir, sunday) == "2026-12-04"  # weekend: catch up to Friday
    assert worker.tick(env, after) is not None
    assert queue.due_scheduled(env.conn, env.dir, after) is None  # done, not repeated
    v, _s = repo.get_settings(env.conn)
    commands.update_settings(env.conn, {"schedule_paused": True}, v)
    assert queue.due_scheduled(env.conn, env.dir, sunday) is None


def test_failed_scheduled_run_is_retried_with_a_gap_and_a_cap(env, world):
    from datetime import UTC, datetime, timedelta

    from risk_engine.pipeline import worker
    two_portfolios(env)
    t = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)
    world.fail_next = [Transient("down")] * 100
    assert worker.tick(env, t) is not None
    # run timestamps use the real clock; align them with the injected test clock
    env.conn.execute("UPDATE runs SET finished_at=?", (t.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),))
    assert queue.due_scheduled(env.conn, env.dir, t + timedelta(minutes=5)) is None  # too soon
    assert queue.due_scheduled(env.conn, env.dir, t + timedelta(minutes=45)) == "2026-12-04"


def test_older_run_never_replaces_a_newer_publication(env, world):
    a, _ = two_portfolios(env)
    world.today = "2026-12-07"
    new_rid, _ = run(env, "2026-12-07")
    old_rid, state = run(env, TODAY)
    assert state == "completed"
    assert outcome(env, old_rid, a)[0] == "superseded"
    assert outcome(env, old_rid, a)[1]["reasons"][0]["rule"] == "newer_result_published"
    assert repo.current_publication(env.conn, a)["run_id"] == new_rid


def test_schedule_catch_up_skips_dates_a_later_run_covered(env, world):
    from conftest import at

    two_portfolios(env)
    world.today = "2026-12-07"
    run(env, "2026-12-07")
    # 10:00 IST on Monday: before the schedule time, the scheduled target would be Friday
    assert queue.due_scheduled(env.conn, env.dir, at("2026-12-07", 10)) is None
