"""risk-backup: consistent backups of a data directory, checksum verification, and restore.

    risk-backup create [--dest DIR]           # default: $RISK_DATA_DIR/backups/backup-<UTC stamp>
    risk-backup list
    risk-backup verify BACKUP
    risk-backup restore BACKUP --target NEW_DATA_DIR

Safe while the worker runs. The control database is copied first with SQLite's
online backup API, then the data files. Every data file is write-once (new
versions get new names), so anything the database snapshot refers to already
exists, complete, when it is copied. Files written after the snapshot may also be
copied; nothing refers to them, so they are harmless.

A backup is a plain directory: control.db, the data folders, and MANIFEST.json
with the SHA-256 of every file. `verify` re-hashes every file and checks that the
accepted data version and every published result can be read back. `restore`
verifies first, refuses a non-empty target, then verifies the restored copy again.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ..storage import DataDir, DatasetStore, repo
from ..storage.db import backup_db, connect, schema_version
from ..storage.fsutil import fsync_dir, read_json, sha256_file, write_json_atomic
from . import common

FORMAT = "risk-engine-backup/1"
COPIED = ("raw", "datasets", "manifests", "results", "config", "inbox")
MANIFEST = "MANIFEST.json"


@dataclass
class Report:
    problems: list[str]
    files: int
    accepted: str | None
    publications: int

    @property
    def ok(self) -> bool:
        return not self.problems


# ---- create -----------------------------------------------------------------------
def create_backup(d: DataDir, dest: Path | None = None, now: datetime | None = None) -> Path:
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    final = Path(dest) if dest else d.backups / f"backup-{stamp}"
    if final.exists():
        raise common.CliError(f"{final} already exists")
    final.parent.mkdir(parents=True, exist_ok=True)
    staging = final.parent / f".partial-{final.name}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    try:
        src = connect(d.control_db, readonly=True)
        try:
            backup_db(src, staging / "control.db")
        finally:
            src.close()
        files: dict[str, dict] = {"control.db": _entry(staging / "control.db")}
        for top in COPIED:
            base = d.root / top
            if not base.exists():
                continue
            for path in sorted(base.rglob("*")):
                rel = path.relative_to(d.root)
                if any(part.startswith(".") for part in rel.parts) or not path.is_file():
                    continue  # staging / temp files of writes still in progress
                out = staging / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, out)
                files[rel.as_posix()] = _entry(out)
        db = connect(staging / "control.db", readonly=True)
        try:
            meta = {"format": FORMAT, "created_at": datetime.now(UTC).isoformat(), "source_dir": str(d.root),
                    "schema_version": schema_version(db), "accepted_data_version": _accepted(db),
                    "code_commit": common.code_commit(), "files": files}
        finally:
            db.close()
        write_json_atomic(staging / MANIFEST, meta)
        for dirpath, _, _ in os.walk(staging):
            fsync_dir(Path(dirpath))
        os.replace(staging, final)
        fsync_dir(final.parent)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return final


def _entry(path: Path) -> dict:
    return {"sha256": sha256_file(path), "bytes": path.stat().st_size}


def _accepted(conn: sqlite3.Connection) -> str | None:
    return repo.accepted_version(conn)


# ---- verify -----------------------------------------------------------------------
def verify_backup(root: Path) -> Report:
    root = Path(root)
    problems: list[str] = []
    mpath = root / MANIFEST
    if not mpath.exists():
        return Report([f"{mpath} not found: not a backup, or the backup did not finish"], 0, None, 0)
    meta = read_json(mpath)
    if meta.get("format") != FORMAT:
        problems.append(f"unknown backup format {meta.get('format')!r}")
    for rel, want in meta["files"].items():
        p = root / rel
        if not p.is_file():
            problems.append(f"missing file {rel}")
        elif p.stat().st_size != want["bytes"] or sha256_file(p) != want["sha256"]:
            problems.append(f"checksum mismatch {rel}")
    if problems:
        return Report(problems, len(meta["files"]), meta.get("accepted_data_version"), 0)
    problems += _check_contents(root)
    accepted, pubs = _summary(root)
    return Report(problems, len(meta["files"]), accepted, pubs)


def _check_contents(root: Path) -> list[str]:
    """The database opens, passes integrity_check, and everything it points at is readable."""
    problems: list[str] = []
    conn = connect(root / "control.db", readonly=True)
    try:
        check = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            return [f"control.db integrity_check: {check}"]
        d = DataDir(root)  # no ensure(): verification must not modify the backup
        store = DatasetStore(d)
        versions = {r[0] for r in conn.execute("SELECT data_version FROM data_versions WHERE accepted=1")}
        current = repo.accepted_version(conn)
        if current:
            versions.add(current)
        for v in sorted(versions):
            try:
                store.verify_manifest(store.load_manifest(v))
            except Exception as err:  # noqa: BLE001 - report every problem, not just the first
                problems.append(f"data version {v}: {err}")
        for r in conn.execute("SELECT DISTINCT portfolio_id, run_id FROM publications"):
            p = d.results / r["run_id"] / f"portfolio={r['portfolio_id']}.json"
            try:
                read_json(p)
            except Exception as err:  # noqa: BLE001
                problems.append(f"published result {p.relative_to(root)}: {err}")
    finally:
        conn.close()
    return problems


def _summary(root: Path) -> tuple[str | None, int]:
    conn = connect(root / "control.db", readonly=True)
    try:
        return repo.accepted_version(conn), int(conn.execute("SELECT COUNT(*) FROM current_publication").fetchone()[0])
    finally:
        conn.close()


# ---- restore ----------------------------------------------------------------------
def restore_backup(backup: Path, target: Path) -> Report:
    backup, target = Path(backup), Path(target)
    if not target.is_absolute():
        raise common.CliError("--target must be an absolute path", common.EXIT_USAGE)
    if target.exists() and any(target.iterdir()):
        raise common.CliError(f"{target} is not empty; restore only into a new or empty directory")
    report = verify_backup(backup)
    if not report.ok:
        raise common.CliError("backup failed verification; nothing restored:\n  " + "\n  ".join(report.problems))
    meta = read_json(backup / MANIFEST)
    d = DataDir.open(target)
    for rel in meta["files"]:
        out = target / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup / rel, out)
    for dirpath, _, _ in os.walk(target):
        fsync_dir(Path(dirpath))
    # re-hash the restored copy, so a bad disk on the target is caught now and not at the next run
    bad = [rel for rel, want in meta["files"].items() if sha256_file(target / rel) != want["sha256"]]
    problems = [f"restored file differs from backup: {rel}" for rel in bad] or _check_contents(d.root)
    accepted, pubs = _summary(d.root)
    return Report(problems, len(meta["files"]), accepted, pubs)


# ---- command ----------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    p = common.base_parser("risk-backup", "Back up, verify and restore a risk engine data directory.")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="write a new backup")
    c.add_argument("--dest", type=Path, help="backup directory to create (default: <data dir>/backups/backup-<stamp>)")
    sub.add_parser("list", help="list backups in <data dir>/backups")
    v = sub.add_parser("verify", help="re-hash a backup and check it can be read back")
    v.add_argument("backup", type=Path)
    r = sub.add_parser("restore", help="restore a backup into a new, empty data directory")
    r.add_argument("backup", type=Path)
    r.add_argument("--target", type=Path, required=True)
    args = p.parse_args(argv)

    def go() -> int:
        if args.cmd == "verify":
            return _print_report(verify_backup(args.backup), f"backup {args.backup}")
        if args.cmd == "restore":
            rep = restore_backup(args.backup, args.target)
            code = _print_report(rep, f"restored into {args.target}")
            if rep.ok:
                print(f"next: export RISK_DATA_DIR={args.target}")
            return code
        d = common.data_dir(args)
        if args.cmd == "create":
            out = create_backup(d, args.dest)
            meta = read_json(out / MANIFEST)
            size = sum(f["bytes"] for f in meta["files"].values())
            print(f"backup written: {out}  ({len(meta['files'])} files, {size / 1e6:.1f} MB, "
                  f"accepted data {meta['accepted_data_version'] or '-'})")
            return common.EXIT_OK
        rows = sorted(x for x in d.backups.iterdir() if (x / MANIFEST).exists()) if d.backups.exists() else []
        for b in rows:
            meta = read_json(b / MANIFEST)
            print(f"{b.name}  {meta['created_at']}  {len(meta['files'])} files  "
                  f"data {meta['accepted_data_version'] or '-'}")
        if not rows:
            print("no backups yet: risk-backup create")
        return common.EXIT_OK

    return common.run_main(go)


def _print_report(rep: Report, what: str) -> int:
    if rep.ok:
        print(f"ok: {what}  ({rep.files} files verified, accepted data {rep.accepted or '-'}, "
              f"{rep.publications} published portfolio(s) readable)")
        return common.EXIT_OK
    print(f"FAILED: {what}", file=sys.stderr)
    for prob in rep.problems:
        print(f"  {prob}", file=sys.stderr)
    return common.EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())

