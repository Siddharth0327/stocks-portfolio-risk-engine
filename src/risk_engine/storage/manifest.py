"""Manifests list files with checksums. Written atomically; never edited afterwards."""
import hashlib
import json
import os
from pathlib import Path


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write via temp file + fsync + rename, then fsync the directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def build_manifest(root: Path, files: list[Path], meta: dict | None = None) -> dict:
    entries = []
    for f in sorted(files):
        entries.append({"path": f.relative_to(root).as_posix(),
                        "bytes": f.stat().st_size, "sha256": sha256_file(f)})
    return {"files": entries, "meta": meta or {}}


def write_manifest(path: Path, manifest: dict) -> str:
    """Refuses to overwrite: a manifest id always names the same content."""
    if path.exists():
        raise FileExistsError(f"manifest already exists: {path}")
    atomic_write_bytes(path, json.dumps(manifest, sort_keys=True, indent=2).encode())
    return sha256_file(path)


def verify_manifest(root: Path, manifest: dict) -> list[str]:
    """Return a list of problems (empty means every file matches)."""
    problems = []
    for e in manifest["files"]:
        p = root / e["path"]
        if not p.exists():
            problems.append(f"missing: {e['path']}")
        elif sha256_file(p) != e["sha256"]:
            problems.append(f"checksum mismatch: {e['path']}")
    return problems


def data_version_id(manifest: dict) -> str:
    """Content-addressed id: same files, same version."""
    body = json.dumps(manifest["files"], sort_keys=True).encode()
    return hashlib.sha256(body).hexdigest()[:16]
