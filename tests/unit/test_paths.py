import pytest

from risk_engine.domain.errors import ConfigError
from risk_engine.storage.paths import data_paths_from_env


def test_missing_env_fails_fast():
    with pytest.raises(ConfigError):
        data_paths_from_env({})


def test_relative_path_rejected():
    with pytest.raises(ConfigError):
        data_paths_from_env({"RISK_DATA_DIR": "relative/dir"})


def test_creates_layout(tmp_path):
    p = data_paths_from_env({"RISK_DATA_DIR": str(tmp_path / "d")})
    for d in (p.inbox, p.raw, p.datasets, p.data_manifests, p.run_manifests, p.runs, p.results, p.logs):
        assert d.is_dir()
    assert p.attempt_dir("r1", 2).as_posix().endswith("runs/r1/attempt=2")
    assert p.dataset_file("prices", 2026, "f1").as_posix().endswith("datasets/prices/year=2026/f1.parquet")
    assert "source=yahoo/fetch_date=2026-12-01/x" in p.raw_dir("yahoo", "2026-12-01", "x").as_posix()
