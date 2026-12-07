"""Versioned Parquet datasets (technical design sections 3, 5, 6).

* Files are written once and never modified; names are content hashes so a rerun
  with the same content reuses the same file.
* A *data version* is a manifest listing files. Unchanged files are reused by
  reference; only affected year partitions are rewritten.
* DuckDB (in-memory) answers analytical queries over just the files needed.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ..domain.errors import VerificationFailed
from .fsutil import fsync_dir, read_json, sha256_file, write_json_atomic
from .paths import DataDir


@dataclass(frozen=True)
class TableSpec:
    name: str
    key: tuple[str, ...]
    columns: dict[str, str]  # column -> pandas kind: int | float | str
    partition: str  # ISO-date column whose year names the partition
    nullable: frozenset[str] = frozenset()


TABLES: dict[str, TableSpec] = {
    "prices": TableSpec(
        "prices", ("instrument_id", "trade_date", "source"),
        {"instrument_id": "int", "trade_date": "str", "source": "str", "close_source": "float",
         "close_adj": "float", "volume": "float", "fetch_id": "str"},
        "trade_date", frozenset({"close_adj", "volume"})),
    "corporate_actions": TableSpec(
        "corporate_actions", ("instrument_id", "ex_date", "type", "source"),
        {"instrument_id": "int", "ex_date": "str", "type": "str", "source": "str", "ratio": "float",
         "cash_amount": "float", "fetch_id": "str"},
        "ex_date", frozenset({"ratio", "cash_amount"})),
    "returns": TableSpec(
        "returns", ("instrument_id", "trade_date"),
        {"instrument_id": "int", "trade_date": "str", "total_return": "float"}, "trade_date"),
    "source_comparisons": TableSpec(
        "source_comparisons", ("instrument_id", "trade_date", "field"),
        {"instrument_id": "int", "trade_date": "str", "field": "str", "primary_value": "float",
         "reference_value": "float", "factor": "float", "relative_diff": "float", "outcome": "str"},
        "trade_date", frozenset({"primary_value", "reference_value", "factor", "relative_diff"})),
}

_PA = {"int": pa.int64(), "float": pa.float64(), "str": pa.string()}


def conform(df: pd.DataFrame, spec: TableSpec) -> pd.DataFrame:
    """Exact columns and dtypes, no sentinel values: missing is null (NaN/None)."""
    missing = [c for c in spec.columns if c not in df.columns]
    if missing:
        raise VerificationFailed(f"{spec.name}: missing columns {missing}")
    out = pd.DataFrame(index=range(len(df)))
    for col, kind in spec.columns.items():
        s = df[col].reset_index(drop=True)
        if kind == "int":
            out[col] = s.astype("int64")
        elif kind == "float":
            out[col] = pd.to_numeric(s, errors="raise").astype("float64")
        else:
            out[col] = s.astype(object).where(s.notna(), None)
    non_null = [c for c in spec.columns if c not in spec.nullable]
    if len(out) and out[non_null].isna().any().any():
        bad = [c for c in non_null if out[c].isna().any()]
        raise VerificationFailed(f"{spec.name}: nulls in non-nullable columns {bad}")
    return out


def check_unique(df: pd.DataFrame, spec: TableSpec) -> None:
    if len(df) and df.duplicated(list(spec.key)).any():
        raise VerificationFailed(f"{spec.name}: duplicate keys {list(spec.key)}")


def arrow_table(df: pd.DataFrame, spec: TableSpec) -> pa.Table:
    schema = pa.schema([(c, _PA[k]) for c, k in spec.columns.items()])
    return pa.Table.from_pandas(df, schema=schema, preserve_index=False)


def write_parquet_deterministic(table: pa.Table, path: Path) -> str:
    """Write, fsync, return sha256. Fixed settings so equal data gives equal bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".parquet")
    os.close(fd)
    try:
        pq.write_table(table, tmp, compression="zstd", use_dictionary=False, write_statistics=True,
                       data_page_version="2.0", row_group_size=1_000_000)
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        digest = sha256_file(Path(tmp))
        os.chmod(tmp, 0o444)
        os.replace(tmp, path)
        fsync_dir(path.parent)
        return digest
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _year(s: pd.Series) -> pd.Series:
    return s.str.slice(0, 4)


class DatasetStore:
    def __init__(self, data_dir: DataDir):
        self.dir = data_dir

    # ---- manifests ------------------------------------------------------
    def manifest_path(self, version: str) -> Path:
        return self.dir.data_manifests / f"{version}.json"

    def load_manifest(self, version: str | None) -> dict[str, Any]:
        if version is None:
            return {"data_version": None, "parent": None, "tables": {}}
        return read_json(self.manifest_path(version))

    def save_manifest(self, tables: dict[str, list[dict]], parent: str | None, run_id: str | None,
                      created_at: str) -> dict[str, Any]:
        body = {t: sorted(refs, key=lambda r: r["path"]) for t, refs in sorted(tables.items()) if refs}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
        manifest = {"data_version": f"dv-{digest}", "parent": parent, "run_id": run_id,
                    "created_at": created_at, "tables": body}
        path = self.manifest_path(manifest["data_version"])
        if not path.exists():
            write_json_atomic(path, manifest, readonly=True)
        return manifest

    def verify_manifest(self, manifest: dict[str, Any]) -> None:
        for _table, refs in manifest["tables"].items():
            for ref in refs:
                p = self.dir.root / ref["path"]
                if not p.exists() or sha256_file(p) != ref["sha256"]:
                    raise VerificationFailed(f"checksum mismatch or missing file: {ref['path']}")

    # ---- writing --------------------------------------------------------
    def _write_file(self, spec: TableSpec, year: str, df: pd.DataFrame) -> dict[str, Any]:
        df = df.sort_values(list(spec.key)).reset_index(drop=True)
        check_unique(df, spec)
        table = arrow_table(df, spec)
        tmp_dir = self.dir.datasets / spec.name / f"year={year}"
        tmp_name = tmp_dir / ".staging.parquet"
        digest = write_parquet_deterministic(table, tmp_name)
        final = tmp_dir / f"{digest[:20]}.parquet"
        if final.exists():
            os.chmod(tmp_name, 0o644)
            tmp_name.unlink()
        else:
            os.replace(tmp_name, final)
            fsync_dir(tmp_dir)
        return {"path": str(final.relative_to(self.dir.root)), "sha256": digest, "rows": len(df),
                "year": year}

    def read_refs(self, refs: Iterable[dict], columns: list[str] | None = None) -> pd.DataFrame:
        paths = [str(self.dir.root / r["path"]) for r in refs]
        if not paths:
            return pd.DataFrame()
        con = duckdb.connect(":memory:")
        try:
            cols = ", ".join(columns) if columns else "*"
            return con.execute(f"SELECT {cols} FROM read_parquet(?)", [paths]).df()
        finally:
            con.close()

    def merge_table(self, table: str, base_refs: list[dict], new_df: pd.DataFrame | None,
                    remove_instruments: Iterable[int] = (), remove_sources: Iterable[str] | None = None
                    ) -> list[dict]:
        """Return the new file list: base + new rows (new wins on key), minus removed rows.

        Only year partitions touched by new rows or removals are rewritten.
        """
        spec = TABLES[table]
        remove = set(int(i) for i in remove_instruments)
        srcs = set(remove_sources) if remove_sources is not None else None
        new_df = conform(new_df, spec) if new_df is not None and len(new_df) else None
        touched: set[str] = set()
        if new_df is not None:
            touched |= set(_year(new_df[spec.partition]))
        if remove:
            for ref in base_refs:
                part = self.read_refs([ref], ["instrument_id"] + (["source"] if "source" in spec.columns else []))
                hit = part["instrument_id"].isin(remove)
                if srcs is not None and "source" in part:
                    hit &= part["source"].isin(srcs)
                if hit.any():
                    touched.add(ref["year"])
        out = [r for r in base_refs if r["year"] not in touched]
        for year in sorted(touched):
            year_refs = [r for r in base_refs if r["year"] == year]
            base = self.read_refs(year_refs)
            if len(base):
                base = conform(base, spec)
                if remove:
                    drop = base["instrument_id"].isin(remove)
                    if srcs is not None and "source" in base:
                        drop &= base["source"].isin(srcs)
                    base = base[~drop]
            frames = [f for f in (base if len(base) else None,
                                  new_df[_year(new_df[spec.partition]) == year] if new_df is not None else None)
                      if f is not None and len(f)]
            if not frames:
                continue
            merged = pd.concat(frames, ignore_index=True).drop_duplicates(list(spec.key), keep="last")
            out.append(self._write_file(spec, year, merged))
        return sorted(out, key=lambda r: r["path"])

    def write_new(self, table: str, df: pd.DataFrame) -> list[dict]:
        return self.merge_table(table, [], df)

    # ---- reading --------------------------------------------------------
    def read(self, manifest: dict[str, Any], table: str, columns: list[str] | None = None,
             where: str | None = None, params: list[Any] | None = None) -> pd.DataFrame:
        """Analytical read of one table of one data version, with optional SQL filter."""
        spec = TABLES[table]
        refs = manifest.get("tables", {}).get(table, [])
        if not refs:
            return pd.DataFrame({c: pd.Series(dtype="object") for c in (columns or spec.columns)})
        paths = [str(self.dir.root / r["path"]) for r in refs]
        sql = f"SELECT {', '.join(columns) if columns else '*'} FROM read_parquet(?)"
        args: list[Any] = [paths]
        if where:
            sql += f" WHERE {where}"
            args += list(params or [])
        con = duckdb.connect(":memory:")
        try:
            return con.execute(sql, args).df()
        finally:
            con.close()


def write_result_table(df: pd.DataFrame, spec: TableSpec, path: Path) -> dict[str, Any]:
    """Write a results-directory table (same schema discipline, no year partitions)."""
    df = conform(df, spec)
    check_unique(df, spec)
    df = df.sort_values(list(spec.key)).reset_index(drop=True)
    digest = write_parquet_deterministic(arrow_table(df, spec), path)
    return {"path": path.name, "sha256": digest, "rows": len(df)}
