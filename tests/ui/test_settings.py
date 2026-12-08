"""Settings and health page: the queries behind it, the pure helpers, and the page itself in AppTest."""
# ruff: noqa: F811  (tests take the imported `setup` fixture as an argument)
from datetime import UTC, datetime, timedelta

import pytest

from risk_engine.domain.errors import ValidationFailed
from risk_engine.services import commands, queries
from risk_engine.sources.synthetic import SyntheticWorld
from risk_engine.storage import repo
from risk_engine.ui import view

pytest.importorskip("streamlit")
from .test_pages import SYMS, TODAY, no_errors, page, run, setup  # noqa: E402,F401  (setup is the shared fixture)

# 2026-12-04 is a Friday; 21:00 IST on that day.
AFTER_CLOSE = datetime(2026, 12, 4, 15, 30, tzinfo=UTC)


# ---- pure helpers -------------------------------------------------------------------
def test_parse_levels_accepts_percent_or_fraction():
    assert view.parse_levels("95, 99") == [0.95, 0.99]
    assert view.parse_levels("0.975 99%") == [0.975, 0.99]
    with pytest.raises(ValidationFailed):
        view.parse_levels("ninety")
    with pytest.raises(ValidationFailed):
        view.parse_levels("  ")


def test_settings_changes_lists_only_real_differences():
    cur = {"schedule_time": "20:00", "confidence_levels": [0.95, 0.99], "unexplained_move_threshold": 0.2,
           "watchlist": ["AAA"], "timezone": "Asia/Kolkata"}
    edited = {"schedule_time": "20:00", "confidence_levels": [0.99, 0.95], "unexplained_move_threshold": 0.2 + 1e-15,
              "watchlist": ["AAA", "BBB"], "timezone": "UTC"}  # timezone is not editable here
    assert view.settings_changes(cur, edited) == {"watchlist": ["AAA", "BBB"]}


def test_health_warnings():
    h = {"worker_alive": False, "heartbeat_stale": False, "backup_age_days": 10.0}
    fresh = {"stocks": [{"symbol": "AAA", "source": "yahoo", "sessions_behind": 6},
                        {"symbol": "BBB", "source": "nse_bhavcopy", "sessions_behind": 9}],
             "stale_after_sessions": 5, "accepted_data_version": "dv-1"}
    out = view.health_warnings(h, fresh, {"paused": True})
    assert len(out) == 4
    assert "No worker" in out[0] and "paused" in out[1] and "AAA" in out[2] and "BBB" not in out[2]
    assert "10 days old" in out[3]
    ok = view.health_warnings({"worker_alive": True, "backup_age_days": 1.0}, {**fresh, "stocks": []}, {"paused": False})
    assert ok == []


def test_small_formatters():
    assert view.format_bytes(512) == "512 B" and view.format_bytes(3 * 1024 * 1024) == "3.0 MB"
    assert view.age_text(None) == "never" and view.age_text(30) == "30 s ago" and view.age_text(7200) == "2 h ago"


# ---- queries ------------------------------------------------------------------------
def test_schedule_status_next_run_skips_weekend_and_pause(setup):
    env = setup()
    s = queries.schedule_status(env.conn, env.dir, now=AFTER_CLOSE)  # Friday after 20:00 IST
    assert s["next_run"].startswith("2026-12-07T20:00")  # Monday
    s = queries.schedule_status(env.conn, env.dir, now=AFTER_CLOSE - timedelta(hours=2))  # Friday 19:00 IST
    assert s["next_run"].startswith("2026-12-04T20:00")
    commands.update_settings(env.conn, {"schedule_paused": True}, expected_version=0)
    assert queries.schedule_status(env.conn, env.dir, now=AFTER_CLOSE)["next_run"] is None


def test_data_freshness_counts_sessions_behind(setup):
    env = setup()
    commands.create_portfolio(env.conn, "Core", {"AAA": 100, "BBB": 5})
    empty = queries.data_freshness(env.conn, env.dir, now=AFTER_CLOSE)
    assert empty["accepted_data_version"] is None and empty["stocks"] == []
    run(env)
    f = queries.data_freshness(env.conn, env.dir, now=AFTER_CLOSE)
    assert f["expected_session"] == TODAY
    yahoo = {s["symbol"]: s for s in f["stocks"] if s["source"] == "yahoo"}
    assert set(yahoo) >= {"AAA", "BBB"}
    assert all(s["last_trade_date"] == TODAY and s["sessions_behind"] == 0 for s in yahoo.values())
    later = queries.data_freshness(env.conn, env.dir, now=AFTER_CLOSE + timedelta(days=4))  # Tuesday
    assert {s["sessions_behind"] for s in later["stocks"] if s["source"] == "yahoo"} == {2}


def test_system_health_reports_stale_heartbeat_failures_and_backups(setup):
    env = setup()
    h = queries.system_health(env.conn, env.dir)
    assert h["last_backup"] is None and h["backup_age_days"] is None and not h["heartbeat_stale"]
    env.conn.execute("INSERT INTO runs(run_id, trigger, mode, state, dedupe_key, as_of_date, heartbeat_at, created_at) "
                     "VALUES ('r1','manual','normal','running','k','2026-12-04','2026-12-04T10:00:00.000000Z',"
                     "'2026-12-04T10:00:00.000000Z')")
    h = queries.system_health(env.conn, env.dir, now=datetime(2026, 12, 4, 10, 10, tzinfo=UTC))
    assert h["heartbeat_stale"] and h["heartbeat_age_seconds"] == 600
    info = commands.back_up_now(env.conn, env.dir)
    h = queries.system_health(env.conn, env.dir)
    assert h["last_backup"]["name"] == info["name"] and h["backup_age_days"] < 0.01
    assert queries.audit_events(env.conn, 1)[0]["action"] == "backup_created"


def test_settings_history_and_imports(setup):
    env = setup()
    commands.update_settings(env.conn, {"retries": 5}, expected_version=0)
    assert queries.settings_history(env.conn) and queries.settings_history(env.conn)[0]["changes"] == {"retries": 5}
    world = SyntheticWorld(SYMS, start="2022-01-03", today=TODAY)
    commands.import_bhavcopy(env.conn, env.dir, "cm04DEC2026bhav.csv", world.bhavcopy_csv(TODAY))
    assert [i["trade_date"] for i in queries.recent_imports(env.conn)] == [TODAY]
    assert queries.data_freshness(env.conn, env.dir, now=AFTER_CLOSE)["latest_reference_date"] == TODAY


# ---- page ---------------------------------------------------------------------------
def test_settings_page_renders_health_on_empty_and_full_data(setup):
    env = setup()
    at = no_errors(page("settings").run())
    assert at.title[0].value == "Settings and health"
    warnings = " ".join(w.value for w in at.warning)
    assert "No worker" in warnings and "no backup" in warnings and "No accepted data" in warnings
    commands.create_portfolio(env.conn, "Core", {"AAA": 100})
    run(env)
    at = no_errors(page("settings").run())
    assert {m.label for m in at.metric} >= {"Worker", "Last good run", "Next scheduled run", "Accepted data"}
    assert "No accepted data" not in " ".join(w.value for w in at.warning)


def test_settings_page_saves_only_changed_fields(setup):
    env = setup()
    at = no_errors(page("settings").run())
    next(t for t in at.text_input if t.label.startswith("Daily run time")).input("21:15")
    next(t for t in at.toggle if t.label == "Pause the schedule").set_value(True)
    next(b for b in at.button if b.label == "Save settings").click().run()
    no_errors(at)
    version, s = repo.get_settings(env.conn)
    assert version == 1 and s.schedule_time == "21:15" and s.schedule_paused
    assert queries.settings_history(env.conn)[0]["changes"] == {"schedule_time": "21:15", "schedule_paused": True}
    assert "Saved settings version 1" in at.success[0].value


def test_settings_page_rejects_invalid_values_without_writing(setup):
    env = setup()
    at = no_errors(page("settings").run())
    next(t for t in at.text_input if t.label.startswith("Daily run time")).input("25:99")
    next(b for b in at.button if b.label == "Save settings").click().run()
    no_errors(at)
    assert "HH:MM" in at.error[0].value
    assert repo.get_settings(env.conn)[0] == 0


def test_settings_page_reports_a_stale_edit(setup):
    env = setup()
    at = no_errors(page("settings").run())
    commands.update_settings(env.conn, {"retries": 4}, expected_version=0)  # another tab saves first
    next(t for t in at.text_input if t.label.startswith("Daily run time")).input("21:00")
    next(b for b in at.button if b.label == "Save settings").click().run()
    no_errors(at)
    assert "Someone changed this" in at.warning[-1].value
    version, s = repo.get_settings(env.conn)
    assert version == 1 and s.schedule_time == "20:00"
    # after the reload the person sees version 1, and saving again works
    next(t for t in at.text_input if t.label.startswith("Daily run time")).input("21:00")
    next(b for b in at.button if b.label == "Save settings").click().run()
    no_errors(at)
    version, s = repo.get_settings(env.conn)
    assert version == 2 and s.retries == 4 and s.schedule_time == "21:00"


def test_settings_page_back_up_now(setup):
    env = setup()
    at = no_errors(page("settings").run())
    next(b for b in at.button if b.label == "Back up now").click().run()
    no_errors(at)
    assert len(queries.backups(env.dir)) == 1
    assert "written" in at.success[0].value
