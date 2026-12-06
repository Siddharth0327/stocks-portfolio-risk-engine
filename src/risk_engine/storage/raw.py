"""Append-only raw evidence store:
raw/source=<source>/fetch_date=<date>/<fetch_id>/{payload, meta.json}."""
from __future__ import annotations

import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

from ..domain.errors import RiskEngineError
from ..domain.types import RawArtifact
from .fsutil import fsync_dir, read_json, sha256_bytes, write_json_atomic
from .paths import DataDir

_SAFE = re.compile(r"^[A-Za-z0-9_.=-]+$")


class RawStore:
    def __init__(self, data_dir: DataDir):
        self.dir = data_dir

    def save(self, source: str, payload: bytes, meta: dict, fetched_at: datetime | None = None
             ) -> RawArtifact:
        if not _SAFE.match(source):
            raise RiskEngineError(f"unsafe source name {source!r}")
        fetched_at = fetched_at or datetime.now(UTC)
        checksum = sha256_bytes(payload)
        fetch_id = f"{fetched_at:%Y%m%dT%H%M%S}-{checksum[:12]}"
        final = self.dir.raw / f"source={source}" / f"fetch_date={fetched_at:%Y-%m-%d}" / fetch_id
        full_meta = {**meta, "source": source, "fetch_id": fetch_id, "fetched_at": fetched_at.isoformat(),
                     "checksum": checksum, "size": len(payload)}
        if final.exists():  # identical second-resolution fetch: keep the evidence we have
            return self.load(fetch_id)
        staging = final.parent / f".staging-{fetch_id}"
        staging.mkdir(parents=True, exist_ok=False)
        try:
            with open(staging / "payload", "wb") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(staging / "payload", 0o444)
            write_json_atomic(staging / "meta.json", full_meta, readonly=True)
            fsync_dir(staging)
            os.replace(staging, final)
            fsync_dir(final.parent)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return RawArtifact(source=source, fetch_id=fetch_id, payload=payload, meta=full_meta)

    def locate(self, fetch_id: str) -> Path:
        if not _SAFE.match(fetch_id):
            raise RiskEngineError(f"unsafe fetch id {fetch_id!r}")
        hits = list(self.dir.raw.glob(f"source=*/fetch_date=*/{fetch_id}"))
        if not hits:
            raise FileNotFoundError(f"raw artifact {fetch_id} not found")
        return hits[0]

    def load(self, fetch_id: str) -> RawArtifact:
        d = self.locate(fetch_id)
        meta = read_json(d / "meta.json")
        payload = (d / "payload").read_bytes()
        if sha256_bytes(payload) != meta["checksum"]:
            raise RiskEngineError(f"raw artifact {fetch_id} fails checksum verification")
        return RawArtifact(source=meta["source"], fetch_id=fetch_id, payload=payload, meta=meta)

    def list_ids(self, source: str) -> list[str]:
        base = self.dir.raw / f"source={source}"
        if not base.exists():
            return []
        return sorted(p.name for p in base.glob("fetch_date=*/*") if not p.name.startswith("."))
