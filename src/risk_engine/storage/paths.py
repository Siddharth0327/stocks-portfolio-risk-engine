import os
from dataclasses import dataclass
from pathlib import Path

from risk_engine.domain.errors import ConfigError

ENV_VAR = "RISK_DATA_DIR"


@dataclass(frozen=True)
class DataPaths:
    root: Path

    @property
    def control_db(self) -> Path: return self.root / "control.db"
    @property
    def inbox(self) -> Path: return self.root / "inbox"
    @property
    def raw(self) -> Path: return self.root / "raw"
    @property
    def datasets(self) -> Path: return self.root / "datasets"
    @property
    def data_manifests(self) -> Path: return self.root / "manifests" / "data"
    @property
    def run_manifests(self) -> Path: return self.root / "manifests" / "run"
    @property
    def runs(self) -> Path: return self.root / "runs"
    @property
    def results(self) -> Path: return self.root / "results"
    @property
    def logs(self) -> Path: return self.root / "logs"
    @property
    def worker_lock(self) -> Path: return self.root / "worker.lock"

    def raw_dir(self, source: str, fetch_date: str, fetch_id: str) -> Path:
        return self.raw / f"source={source}" / f"fetch_date={fetch_date}" / fetch_id

    def dataset_file(self, table: str, year: int, file_id: str) -> Path:
        return self.datasets / table / f"year={year}" / f"{file_id}.parquet"

    def attempt_dir(self, run_id: str, attempt: int) -> Path:
        return self.runs / run_id / f"attempt={attempt}"

    def result_dir(self, run_id: str) -> Path:
        return self.results / run_id

    def ensure(self) -> "DataPaths":
        for d in (self.inbox, self.raw, self.datasets, self.data_manifests,
                  self.run_manifests, self.runs, self.results, self.logs):
            d.mkdir(parents=True, exist_ok=True)
        probe = self.root / ".write_probe"
        try:
            probe.write_text("x")
            probe.unlink()
        except OSError as e:
            raise ConfigError(f"{self.root} is not writable: {e}") from e
        return self


def data_paths_from_env(env: dict[str, str] | None = None) -> DataPaths:
    """Fail fast if RISK_DATA_DIR is missing, relative or unwritable."""
    value = (env if env is not None else os.environ).get(ENV_VAR)
    if not value:
        raise ConfigError(f"{ENV_VAR} must be set to an absolute path outside the repository")
    root = Path(value)
    if not root.is_absolute():
        raise ConfigError(f"{ENV_VAR} must be absolute, got {value!r}")
    root.mkdir(parents=True, exist_ok=True)
    return DataPaths(root).ensure()
