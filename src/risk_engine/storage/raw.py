"""Immutable raw artifacts: payload + meta.json with checksum, never overwritten."""
import json
from dataclasses import dataclass
from pathlib import Path

from risk_engine.domain.errors import SchemaChanged

from .manifest import atomic_write_bytes, sha256_file
from .paths import DataPaths


@dataclass(frozen=True)
class RawArtifact:
    source: str
    fetch_id: str
    directory: Path

    @property
    def payload(self) -> Path:
        return self.directory / "payload"

    def meta(self) -> dict:
        return json.loads((self.directory / "meta.json").read_text())

    def verify(self) -> None:
        if sha256_file(self.payload) != self.meta()["sha256"]:
            raise SchemaChanged(f"raw artifact corrupted: {self.directory}")


def save_raw(paths: DataPaths, source: str, fetch_date: str, fetch_id: str,
             payload: bytes, meta: dict) -> RawArtifact:
    d = paths.raw_dir(source, fetch_date, fetch_id)
    if d.exists():
        raise FileExistsError(f"raw artifact already exists: {d}")
    atomic_write_bytes(d / "payload", payload)
    full = {**meta, "source": source, "fetch_id": fetch_id, "fetch_date": fetch_date,
            "sha256": sha256_file(d / "payload"), "bytes": len(payload)}
    atomic_write_bytes(d / "meta.json", json.dumps(full, sort_keys=True, indent=2).encode())
    return RawArtifact(source, fetch_id, d)
