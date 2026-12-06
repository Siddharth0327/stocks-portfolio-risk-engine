"""Data directory layout (technical design section 3).

`RISK_DATA_DIR` is mandatory, absolute, writable and must not sit inside a Git
working tree: holdings, databases and market data never go into version control.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..domain.errors import RiskEngineError


class DataDirError(RiskEngineError):
    pass


def _inside_git_repo(p: Path) -> bool:
    return any((parent / ".git").exists() for parent in [p, *p.parents])


@dataclass(frozen=True)
class DataDir:
    root: Path

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None, allow_in_repo: bool = False) -> DataDir:
        raw = (env if env is not None else os.environ).get("RISK_DATA_DIR")
        if not raw:
            raise DataDirError("RISK_DATA_DIR is not set; it must be an absolute path outside the repository")
        return cls.open(Path(raw), allow_in_repo=allow_in_repo)

    @classmethod
    def open(cls, root: Path, allow_in_repo: bool = False) -> DataDir:
        root = Path(root)
        if not root.is_absolute():
            raise DataDirError(f"data directory must be absolute, got {root}")
        if not allow_in_repo and _inside_git_repo(root):
            raise DataDirError(f"data directory {root} is inside a Git working tree")
        d = cls(root)
        d.ensure()
        return d

    # ---- layout -------------------------------------------------------
    @property
    def control_db(self) -> Path:
        return self.root / "control.db"

    @property
    def lock_file(self) -> Path:
        return self.root / "worker.lock"

    @property
    def inbox(self) -> Path:
        return self.root / "inbox"

    @property
    def raw(self) -> Path:
        return self.root / "raw"

    @property
    def datasets(self) -> Path:
        return self.root / "datasets"

    @property
    def data_manifests(self) -> Path:
        return self.root / "manifests" / "data"

    @property
    def run_manifests(self) -> Path:
        return self.root / "manifests" / "run"

    @property
    def runs(self) -> Path:
        return self.root / "runs"

    @property
    def results(self) -> Path:
        return self.root / "results"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def config(self) -> Path:
        return self.root / "config"

    def ensure(self) -> None:
        for p in (self.root, self.inbox, self.raw, self.datasets, self.data_manifests,
                  self.run_manifests, self.runs, self.results, self.logs, self.backups, self.config):
            p.mkdir(parents=True, exist_ok=True)
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, prefix=".w", delete=True):
                pass
        except OSError as e:  # fail fast, before any run starts
            raise DataDirError(f"data directory {self.root} is not writable: {e}") from e
