"""Shared fixtures: a temp data directory, a synthetic market, and a ready Env."""
from datetime import UTC, datetime

import pytest

from risk_engine.pipeline import Env
from risk_engine.sources.synthetic import SyntheticWorld
from risk_engine.storage import DataDir, open_db

SYMS = ["AAA", "BBB", "CCC", "DDD"]
TODAY = "2026-12-04"  # a Friday


@pytest.fixture()
def world():
    return SyntheticWorld(SYMS, start="2022-01-03", today=TODAY)


@pytest.fixture()
def env(tmp_path, world):
    d = DataDir.open(tmp_path / "data", allow_in_repo=True)
    conn = open_db(d.control_db, d.backups)
    e = Env.create(d, conn, world.yahoo_adapter, sleep=lambda s: None, code_commit="test")
    yield e
    conn.close()


def at(date: str, hour: int = 20) -> datetime:
    """A UTC instant that is `hour`:00 IST on `date` (approximately; IST = UTC+5:30)."""
    y, m, d = (int(x) for x in date.split("-"))
    return datetime(y, m, d, hour, 0, tzinfo=UTC).replace(hour=hour - 6 if hour >= 6 else hour)
