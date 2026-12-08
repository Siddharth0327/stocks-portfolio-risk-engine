"""Dashboard pages driven headlessly with Streamlit's AppTest, on a real synthetic pipeline run.

Each test renders one page against a real data directory and SQLite database, clicks
what a person would click, and checks the effect through the service layer.
"""
import json
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from risk_engine.pipeline import Env, execute_run, queue  # noqa: E402
from risk_engine.services import commands, queries  # noqa: E402
from risk_engine.sources.synthetic import SyntheticWorld  # noqa: E402
from risk_engine.storage import DataDir, open_db, repo  # noqa: E402

SYMS = ["AAA", "BBB", "CCC", "DDD"]
TODAY = "2026-12-04"
APP = Path(__file__).resolve().parents[2] / "src" / "risk_engine" / "ui" / "app.py"
TIMEOUT = 30


def page(name: str) -> AppTest:
    return AppTest.from_string(f"from risk_engine.ui import pages\npages.{name}()\n", default_timeout=TIMEOUT)


def no_errors(at: AppTest) -> AppTest:
    assert not at.exception, [e.value for e in at.exception]
    return at


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    def make(shocks=None):
        world = SyntheticWorld(SYMS, start="2022-01-03", today=TODAY)
        world.shocks = shocks or {}
        d = DataDir.open(tmp_path / "data", allow_in_repo=True)
        conn = open_db(d.control_db, d.backups)
        env = Env.create(d, conn, world.yahoo_adapter, sleep=lambda s: None, code_commit="test")
        monkeypatch.setenv("RISK_DATA_DIR", str(d.root))
        return env
    return make


def run(env, mode="normal"):
    rid, _ = queue.enqueue(env.conn, "manual", TODAY, mode, dedupe_key=f"t:{np.random.random()}")
    assert queue.claim_next(env.conn, "test") == rid
    assert execute_run(env, rid) == "completed"
    return rid


def test_app_shows_a_clear_error_without_a_data_dir(monkeypatch):
    monkeypatch.delenv("RISK_DATA_DIR", raising=False)
    at = AppTest.from_file(str(APP), default_timeout=TIMEOUT).run()
    assert "RISK_DATA_DIR" in at.error[0].value


def test_app_opens_on_results(setup):
    setup()
    at = no_errors(AppTest.from_file(str(APP), default_timeout=TIMEOUT).run())
    assert at.title[0].value == "Results"
    assert "No portfolios yet" in at.info[0].value


def test_results_shows_published_figures(setup):
    env = setup()
    pid = commands.create_portfolio(env.conn, "Core", {"AAA": 100, "BBB": 50})
    run(env)
    at = no_errors(page("results").run())
    body = queries.published_result(env.conn, env.dir, pid)
    var95 = next(r for r in body["risk"] if r["metric"] == "var_hist" and r["confidence"] == 0.95)
    labels = {m.label: m.value for m in at.metric}
    assert labels["1-day VaR 95%"].startswith(f"{var95['value']:.2%}")
    assert f"As of **{TODAY}**" in at.caption[0].value
    assert len(at.dataframe) >= 2  # weights + risk table


def test_results_rollback_repoints_the_portfolio(setup):
    env = setup()
    pid = commands.create_portfolio(env.conn, "Core", {"AAA": 100})
    run(env)
    first = repo.current_publication(env.conn, pid)["publication_id"]
    commands.set_holdings(env.conn, pid, {"AAA": 100, "CCC": 5}, 1)
    run(env)
    at = no_errors(page("results").run())
    at.text_input[0].input("bad holdings change")
    at.button[0].click().run()  # the rollback form's submit button
    no_errors(at)
    pubs = queries.publications(env.conn, pid)
    assert pubs[0]["action"] == "rollback" and pubs[0]["run_id"] == next(
        p["run_id"] for p in pubs if p["publication_id"] == first)


def test_holdings_create_and_save_new_version(setup):
    env = setup()
    at = no_errors(page("holdings").run())
    at.text_input[0].input("Core")
    at.text_area[0].input("aaa, 10\nBBB, 5")
    at.button[0].click().run()
    no_errors(at)
    ports = queries.portfolios(env.conn)
    assert [(p["name"], dict(p["holdings"])) for p in ports] == [("Core", {"AAA": 10, "BBB": 5})]
    assert "Created portfolio Core" in at.success[0].value

    at = no_errors(page("holdings").run())
    save = next(b for b in at.button if b.label == "Save holdings")
    save.click().run()
    no_errors(at)
    assert queries.portfolios(env.conn)[0]["holdings_version"] == 2


def test_holdings_rejects_bad_input_without_writing(setup):
    env = setup()
    at = page("holdings").run()
    at.text_input[0].input("Core")
    at.text_area[0].input("AAA, -3")
    at.button[0].click().run()
    no_errors(at)
    assert at.error and queries.portfolios(env.conn) == []


def test_holdings_auto_publish_toggle(setup):
    env = setup()
    commands.create_portfolio(env.conn, "Core", {"AAA": 1})
    at = no_errors(page("holdings").run())
    at.toggle[0].set_value(False).run()
    no_errors(at)
    assert queries.portfolios(env.conn)[0]["auto_publish"] is False


def test_runs_run_now_queues_and_coalesces(setup):
    env = setup()
    at = no_errors(page("runs").run())
    run_now = next(b for b in at.button if b.label == "Run now")
    run_now.click().run()
    no_errors(at)
    queued = [r for r in queries.runs(env.conn) if r["state"] == "queued"]
    assert len(queued) == 1 and queued[0]["mode"] == "normal"
    next(b for b in at.button if b.label == "Run now").click().run()
    assert "already queued" in at.success[0].value
    assert len([r for r in queries.runs(env.conn) if r["state"] == "queued"]) == 1


def test_runs_cancel_queued_run(setup):
    env = setup()
    rid, _ = commands.trigger_run(env.conn, env.dir, mode="preview")
    at = no_errors(page("runs").run())
    next(b for b in at.button if b.label == "Cancel this run").click().run()
    no_errors(at)
    assert next(r for r in queries.runs(env.conn) if r["run_id"] == rid)["state"] == "cancelled"


def test_review_finding_accept_then_rerun_publishes(setup):
    env = setup(shocks={"BBB": [("2026-12-04", 1.5)]})
    pid = commands.create_portfolio(env.conn, "Core", {"AAA": 100, "BBB": 50})
    run(env)
    at = no_errors(page("review").run())
    assert any("unexplained_move" in e.label for e in at.expander)
    at.text_input[0].input("results announcement")
    at.button[0].click().run()  # Record decision (accept is the default choice)
    no_errors(at)
    q = queries.review_queue(env.conn)
    assert q[0]["decision"] == "accept"
    run(env)
    assert queries.portfolios(env.conn)[0]["latest_state"] == "published"
    assert queries.published_result(env.conn, env.dir, pid) is not None


def test_review_decision_needs_a_reason(setup):
    env = setup(shocks={"BBB": [("2026-12-04", 1.5)]})
    commands.create_portfolio(env.conn, "Core", {"BBB": 50})
    run(env)
    at = page("review").run()
    at.button[0].click().run()
    no_errors(at)
    assert "reason" in at.error[0].value
    assert queries.review_queue(env.conn)[0]["decision"] is None


def test_review_approve_and_reject_results(setup):
    env = setup()
    a = commands.create_portfolio(env.conn, "Core", {"AAA": 100})
    b = commands.create_portfolio(env.conn, "Solo", {"CCC": 10})
    commands.set_auto_publish(env.conn, a, False)
    commands.set_auto_publish(env.conn, b, False)
    run(env)
    at = no_errors(page("review").run())
    assert len(queries.awaiting_approval(env.conn)) == 2
    approve = [x for x in at.button if x.label == "Approve and publish"]
    approve[0].click().run()
    no_errors(at)
    assert len(queries.awaiting_approval(env.conn)) == 1
    at.text_input[0].input("numbers look off")
    next(x for x in at.button if x.label == "Reject").click().run()
    no_errors(at)
    assert queries.awaiting_approval(env.conn) == []
    published = [p for p in queries.portfolios(env.conn) if p["published_run"]]
    assert len(published) == 1


def test_what_if_matches_published_for_same_holdings_and_shows_change(setup):
    env = setup()
    pid = commands.create_portfolio(env.conn, "Core", {"AAA": 100, "BBB": 50})
    run(env)
    at = no_errors(page("what_if").run())
    next(b for b in at.button if b.label == "Calculate").click().run()
    no_errors(at)
    body = queries.published_result(env.conn, env.dir, pid)
    var95 = next(r for r in body["risk"] if r["metric"] == "var_hist" and r["confidence"] == 0.95)
    tile = next(m for m in at.metric if m.label == "1-day VaR 95%")
    assert tile.value == f"{var95['value']:.2%}"
    assert tile.delta.startswith("+0.00 pts")  # same holdings, same data: no change
    assert "Data version" in at.caption[-1].value


def test_what_if_unknown_symbol_is_reported(setup):
    env = setup()
    commands.create_portfolio(env.conn, "Core", {"AAA": 100})
    run(env)
    at = page("what_if").run()
    # replace the editor contents with an unknown symbol
    at.session_state["whatif_editor_1"] = {"edited_rows": {"0": {"symbol": "ZZZ"}}, "added_rows": [], "deleted_rows": []}
    next(b for b in at.button if b.label == "Calculate").click().run()
    no_errors(at)
    assert "ZZZ" in at.error[0].value


def test_pages_write_nothing_on_plain_render(setup):
    """Rendering a page must not change data: compare audit trail before and after."""
    env = setup()
    commands.create_portfolio(env.conn, "Core", {"AAA": 100})
    run(env)
    before = json.dumps(queries.audit_events(env.conn), default=str)
    for name in ("results", "holdings", "runs", "review", "what_if", "settings"):
        no_errors(page(name).run())
    assert json.dumps(queries.audit_events(env.conn), default=str) == before
