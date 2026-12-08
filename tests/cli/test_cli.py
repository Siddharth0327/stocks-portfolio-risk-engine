"""The command-line tools, driven the way a person would from a terminal (in-process for speed)."""
from __future__ import annotations

import fcntl
import json
from datetime import UTC, datetime

import pytest

from risk_engine.cli import backup, bench, enqueue, portfolio, status, ui, worker
from risk_engine.cli.common import EXIT_BUSY, EXIT_ERROR, EXIT_OK, EXIT_USAGE
from risk_engine.pipeline import queue
from risk_engine.services import commands, queries
from risk_engine.storage import DataDir, open_db, repo

DAY = "2026-12-04"  # a Friday


@pytest.fixture()
def data(tmp_path, monkeypatch):
    root = tmp_path / "data"
    monkeypatch.setenv("RISK_DATA_DIR", str(root))
    monkeypatch.setenv("RISK_SYNTHETIC_TODAY", DAY)
    monkeypatch.setenv("RISK_CODE_COMMIT", "cli-test")
    monkeypatch.delenv("RISK_SOURCE", raising=False)
    d = DataDir.open(root)
    conn = open_db(d.control_db, d.backups)
    sv, _ = repo.get_settings(conn)  # no wall-clock scheduling inside tests
    commands.update_settings(conn, {"schedule_paused": True}, sv)
    conn.close()
    return d


def db(d: DataDir):
    return open_db(d.control_db, d.backups)


def setup_and_run(d: DataDir, capsys) -> None:
    assert portfolio.main(["create", "Core", "AAA=100", "BBB=50"]) == EXIT_OK
    assert portfolio.main(["create", "Solo", "CCC=10"]) == EXIT_OK
    assert enqueue.main(["--as-of", DAY]) == EXIT_OK
    assert worker.main(["--once", "--source", "synthetic"]) == EXIT_OK
    capsys.readouterr()


# ---- the whole flow ------------------------------------------------------------
def test_end_to_end_from_the_terminal(data, capsys):
    setup_and_run(data, capsys)
    assert portfolio.main(["list"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Core" in out and "latest=published" in out
    assert portfolio.main(["show", "1"]) == EXIT_OK
    out = capsys.readouterr().out
    assert f"as of {DAY}" in out and "var_hist" in out
    assert portfolio.main(["show", "1", "--json"]) == EXIT_OK
    body = json.loads(capsys.readouterr().out)
    assert body["meta"]["code_commit"] == "cli-test" and body["meta"]["as_of_date"] == DAY
    assert status.main([]) == EXIT_OK
    assert "completed" in capsys.readouterr().out
    assert (data.logs / "worker.jsonl").read_text().strip()  # JSON-lines log written


def test_enqueue_coalesces_duplicates_and_rejects_bad_dates(data, capsys):
    assert enqueue.main(["--as-of", DAY]) == EXIT_OK
    assert enqueue.main(["--as-of", DAY]) == EXIT_OK
    out = capsys.readouterr().out.splitlines()
    assert out[0].split()[0] == out[1].split()[0] and out[1].endswith("already queued")
    with pytest.raises(SystemExit):
        enqueue.main(["--as-of", "04/12/2026"])


def test_schedule_trigger_enqueues_nothing_when_paused(data, capsys):
    assert enqueue.main(["--trigger", "schedule"]) == EXIT_OK
    assert "nothing due" in capsys.readouterr().out
    conn = db(data)
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_worker_once_with_empty_queue(data, capsys):
    assert worker.main(["--once", "--source", "synthetic"]) == EXIT_OK
    assert "queue empty" in capsys.readouterr().out


def test_second_worker_exits_busy(data, capsys):
    with open(data.lock_file, "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert worker.main(["--once", "--source", "synthetic"]) == EXIT_BUSY
    assert "already running" in capsys.readouterr().err


def test_failed_run_gives_nonzero_exit(data, capsys):
    portfolio.main(["create", "Core", "AAA=1"])
    enqueue.main(["--as-of", "2026-12-05"])  # a Saturday
    assert worker.main(["--once", "--source", "synthetic"]) == EXIT_ERROR
    assert "not_a_session" in capsys.readouterr().out


def test_data_dir_never_mixes_sources(data, capsys):
    assert worker.main(["--once", "--source", "synthetic"]) == EXIT_OK
    assert worker.main(["--once", "--source", "yahoo"]) == EXIT_USAGE
    assert "refusing to mix" in capsys.readouterr().err


def test_missing_data_dir_is_a_clear_error(monkeypatch, capsys):
    monkeypatch.delenv("RISK_DATA_DIR", raising=False)
    assert status.main([]) == EXIT_USAGE
    assert "RISK_DATA_DIR" in capsys.readouterr().err


def test_bad_holding_syntax(data, capsys):
    assert portfolio.main(["create", "X", "AAA"]) == EXIT_USAGE
    assert portfolio.main(["create", "X", "AAA=1.5"]) == EXIT_USAGE
    assert portfolio.main(["create", "X", "AAA=-3"]) == EXIT_ERROR  # service-layer validation
    assert portfolio.main(["show", "9"]) == EXIT_ERROR


def test_set_holdings_makes_a_new_version(data, capsys):
    portfolio.main(["create", "Core", "AAA=1"])
    assert portfolio.main(["set", "1", "AAA=2", "BBB=3"]) == EXIT_OK
    assert "version 2" in capsys.readouterr().out


# ---- backups -----------------------------------------------------------------
def test_backup_verify_restore_round_trip(data, tmp_path, capsys, monkeypatch):
    setup_and_run(data, capsys)
    dest = tmp_path / "bk"
    assert backup.main(["create", "--dest", str(dest)]) == EXIT_OK
    assert backup.main(["verify", str(dest)]) == EXIT_OK
    target = tmp_path / "restored"
    assert backup.main(["restore", str(dest), "--target", str(target)]) == EXIT_OK
    capsys.readouterr()

    # the restored directory serves the same published numbers ...
    conn = db(data)
    original = queries.published_result(conn, data, 1)
    rd = DataDir.open(target)
    rconn = db(rd)
    restored = queries.published_result(rconn, rd, 1)
    assert restored["risk"] == original["risk"] and restored["meta"] == original["meta"]
    # ... and a fresh run on it reproduces them from the restored data
    assert json.loads((rd.config / "source.json").read_text())["source"] == "synthetic"
    rid, _ = queue.enqueue(rconn, "manual", DAY, "preview", dedupe_key="restore-check")
    rconn.close()
    monkeypatch.setenv("RISK_DATA_DIR", str(target))
    assert worker.main(["--once"]) == EXIT_OK
    again = queries.result_for_run(rd, rid, 1)
    assert again["risk"] == original["risk"]


def test_backup_detects_corruption_and_restore_refuses(data, tmp_path, capsys):
    setup_and_run(data, capsys)
    dest = tmp_path / "bk"
    backup.main(["create", "--dest", str(dest)])
    victim = next((dest / "results").rglob("portfolio=1.json"))
    victim.chmod(0o644)
    victim.write_text(victim.read_text() + " ")
    assert backup.main(["verify", str(dest)]) == EXIT_ERROR
    assert "checksum mismatch" in capsys.readouterr().err
    target = tmp_path / "restored"
    assert backup.main(["restore", str(dest), "--target", str(target)]) == EXIT_ERROR
    assert not target.exists() or not any(target.iterdir())


def test_restore_refuses_a_non_empty_target(data, tmp_path, capsys):
    backup.main(["create", "--dest", str(tmp_path / "bk")])
    target = tmp_path / "busy"
    target.mkdir()
    (target / "something").write_text("x")
    assert backup.main(["restore", str(tmp_path / "bk"), "--target", str(target)]) == EXIT_ERROR
    assert "not empty" in capsys.readouterr().err


def test_backup_default_location_and_list(data, capsys):
    assert backup.main(["create"]) == EXIT_OK
    assert backup.main(["list"]) == EXIT_OK
    assert "backup-" in capsys.readouterr().out
    assert not any(p.name.startswith(".partial") for p in data.backups.iterdir())


def test_backup_root_from_env_verify_and_prune(data, tmp_path, monkeypatch, capsys):
    root = tmp_path / "offsite"
    monkeypatch.setenv("RISK_BACKUP_DIR", str(root))
    stamps = ["20261201T000000Z", "20261202T000000Z", "20261203T000000Z"]
    for s in stamps:
        backup.create_backup(data, root=root, now=datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC))
    assert backup.main(["create", "--verify"]) == EXIT_OK
    out = capsys.readouterr().out
    assert str(root) in out and "ok: backup" in out
    (root / "notes").mkdir()  # not a backup: prune must leave it alone
    (root / ".partial-backup-20261130T000000Z").mkdir()
    assert backup.main(["prune", "--keep", "2"]) == EXIT_OK
    left = sorted(p.name for p in root.iterdir())
    assert "backup-20261201T000000Z" not in left and "backup-20261202T000000Z" not in left
    assert "backup-20261203T000000Z" in left and "notes" in left and len(backup.list_backups(root)) == 2
    assert not any(data.backups.iterdir())  # nothing went to the default location


def test_backup_prune_rejects_keep_zero_and_relative_root(data, capsys):
    assert backup.main(["prune", "--keep", "0"]) == EXIT_USAGE
    assert backup.main(["--root", "relative/dir", "list"]) == EXIT_USAGE



# ---- the other entry points ----------------------------------------------------
def test_bench_small(capsys):
    assert bench.main(["--stocks", "6", "--portfolios", "2", "--holdings", "3",
                       "--history-start", "2024-06-01", "--json"]) == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["runs"]["full_history"]["seconds"] > 0 and out["runs"]["incremental"]["stages"]["fetch"] >= 0


def test_ui_reports_missing_app(data, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(ui, "app_path", lambda: tmp_path / "nope" / "app.py")
    assert ui.main([]) == EXIT_ERROR
    assert "not built yet" in capsys.readouterr().err


# ---- pipeline guards found while wiring the CLI ---------------------------------
def test_older_session_never_replaces_a_newer_publication(data, capsys, monkeypatch):
    monkeypatch.setenv("RISK_SYNTHETIC_TODAY", "2026-12-07")
    portfolio.main(["create", "Core", "AAA=100"])
    enqueue.main(["--as-of", "2026-12-07"])
    worker.main(["--once", "--source", "synthetic"])
    enqueue.main(["--as-of", DAY])
    worker.main(["--once"])
    conn = db(data)
    assert queries.published_result(conn, data, 1)["meta"]["as_of_date"] == "2026-12-07"
    states = [r[0] for r in conn.execute("SELECT o.state FROM portfolio_outcomes o JOIN runs r USING(run_id) "
                                         "ORDER BY r.created_at")]
    assert states == ["published", "superseded"]


def test_schedule_skips_a_session_older_than_a_completed_run(data, capsys, monkeypatch):
    monkeypatch.setenv("RISK_SYNTHETIC_TODAY", "2026-12-07")
    portfolio.main(["create", "Core", "AAA=100"])
    enqueue.main(["--as-of", "2026-12-07"])
    worker.main(["--once", "--source", "synthetic"])
    conn = db(data)
    sv, _ = repo.get_settings(conn)
    commands.update_settings(conn, {"schedule_paused": False}, sv)
    # Monday 16:00 IST: before the 20:00 schedule, so the due session would be Friday
    now = datetime(2026, 12, 7, 10, 30, tzinfo=UTC)
    assert queue.due_scheduled(conn, data, now) is None


def test_schedule_skips_a_session_older_than_a_queued_run(data):
    conn = db(data)
    commands.create_portfolio(conn, "Core", {"AAA": 1})
    sv, _ = repo.get_settings(conn)
    commands.update_settings(conn, {"schedule_paused": False}, sv)
    queue.enqueue(conn, "manual", "2026-12-07", "normal")
    assert queue.due_scheduled(conn, data, datetime(2026, 12, 7, 10, 30, tzinfo=UTC)) is None
