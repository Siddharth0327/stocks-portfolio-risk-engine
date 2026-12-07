"""Run executor: plan -> fetch -> parse -> candidate -> quality -> compute -> verify -> publish.

Rules the code enforces:
* A run reads one holdings snapshot and one settings version, fixed at plan time.
* Nothing is published until verify passes; publish is one short transaction.
* Fetch results are reused when a rerun has identical inputs (resume after crash or failure).
* Cancellation and the time limit are checked between stages and between fetch chunks.
* A failed run leaves every previous publication and the accepted baseline untouched.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from ..domain.errors import (
    NotYetAvailable,
    RunCancelled,
    RunFailed,
    SchemaChanged,
    SourceError,
    VerificationFailed,
)
from ..domain.settings import Settings
from ..domain.types import PRIMARY_SOURCE, REFERENCE_SOURCE, FetchRequest, OutcomeState, RunState
from ..quality import CheckContext, finding_to_dict, gate, resolve, run_rules
from ..sources.base import RetryPolicy, call_with_retries
from ..sources.bhavcopy import BhavcopyAdapter
from ..storage import DataDir, DatasetStore, RawStore, audit, repo, tx, utcnow
from ..storage.fsutil import read_json, write_json_atomic
from .calendar import TradingCalendar, load_calendar
from .compute import compute_portfolio, effective_calendar, result_body

CHUNK = 25
PRICE_COLS = ["instrument_id", "trade_date", "close_source", "close_adj", "volume", "fetch_id"]
ACTION_COLS = ["instrument_id", "ex_date", "type", "ratio", "cash_amount"]
STAGES = ["plan", "fetch", "parse", "candidate", "quality", "compute", "verify", "publish"]


@dataclass
class Env:
    dir: DataDir
    conn: sqlite3.Connection
    primary: Any  # YahooAdapter-like: fetch(request) -> [RawArtifact], parse(artifact) -> ParsedData
    raw: RawStore
    store: DatasetStore
    reference: BhavcopyAdapter = field(default_factory=BhavcopyAdapter)
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    code_commit: str = "unknown"

    @classmethod
    def create(cls, data_dir: DataDir, conn: sqlite3.Connection, primary_factory, **kw) -> Env:
        raw = RawStore(data_dir)
        return cls(data_dir, conn, primary_factory(raw), raw, DatasetStore(data_dir), **kw)


class RunCtx:
    """Mutable facts one run accumulates; never shared between runs."""

    def __init__(self, run: sqlite3.Row, settings: Settings, settings_version: int):
        self.run = run
        self.run_id: str = run["run_id"]
        self.mode: str = run["mode"]
        self.as_of: str = run["as_of_date"]
        self.settings = settings
        self.settings_version = settings_version
        self.started = time.monotonic()
        self.snapshot: dict[int, dict] = {}
        self.accepted: str | None = None
        self.decision_cursor = 0
        self.plan: dict = {}
        self.fetch_ids: list[str] = []
        self.full_history: set[int] = set()
        self.candidate: dict = {}
        self.findings: list = []
        self.resolved: list = []
        self.auto_non_sessions: list[str] = []
        self.outcomes: dict[int, dict] = {}
        self.result_files: dict[int, str] = {}
        self.reused: list[str] = []


# ---- step bookkeeping ---------------------------------------------------------
def _hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:24]


def _check(env: Env, st: RunCtx) -> None:
    row = env.conn.execute("SELECT cancel_requested FROM runs WHERE run_id=?", (st.run_id,)).fetchone()
    env.conn.execute("UPDATE runs SET heartbeat_at=? WHERE run_id=? AND state='running'", (utcnow(), st.run_id))
    if row and row["cancel_requested"]:
        raise RunCancelled(st.run_id)
    if time.monotonic() - st.started > st.settings.run_time_limit_seconds:
        raise RunFailed("time_limit", f"run exceeded {st.settings.run_time_limit_seconds}s")


def _step(env: Env, st: RunCtx, name: str, input_hash: str, fn: Callable[[], dict],
          reusable: Callable[[dict], bool] | None = None) -> dict:
    """Run a stage, or reuse an identical earlier result when `reusable` accepts it."""
    _check(env, st)
    prev = env.conn.execute(
        "SELECT output_ref FROM run_steps WHERE step=? AND input_hash=? AND state='ok' AND run_id<>? "
        "ORDER BY started_at DESC LIMIT 1", (name, input_hash, st.run_id)).fetchone()
    attempt = int(env.conn.execute("SELECT COALESCE(MAX(attempt),0)+1 FROM run_steps WHERE run_id=? AND step=?",
                                   (st.run_id, name)).fetchone()[0])
    started = utcnow()
    if prev is not None and reusable is not None:
        out = json.loads(prev["output_ref"])
        if reusable(out):
            env.conn.execute("INSERT INTO run_steps VALUES (?,?,?,?,?,?,?,?,?,?,1)",
                             (st.run_id, name, attempt, "ok", input_hash, prev["output_ref"], _hash(out), None,
                              started, utcnow()))
            st.reused.append(name)
            return out
    try:
        out = fn()
    except BaseException as err:
        code = getattr(err, "code", type(err).__name__)
        env.conn.execute("INSERT INTO run_steps VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                         (st.run_id, name, attempt, "failed", input_hash, None, None, str(code), started, utcnow()))
        raise
    ref = json.dumps(out, sort_keys=True, default=str)
    env.conn.execute("INSERT INTO run_steps VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                     (st.run_id, name, attempt, "ok", input_hash, ref, _hash(out), None, started, utcnow()))
    return out


# ---- stage: plan ----------------------------------------------------------------
def _calendar(env: Env) -> TradingCalendar:
    return load_calendar(env.dir.config, repo.calendar_overrides(env.conn))


def stage_plan(env: Env, st: RunCtx) -> dict:
    st.snapshot = repo.holdings_snapshot(env.conn)
    st.accepted = repo.accepted_version(env.conn)
    st.decision_cursor = repo.max_decision_id(env.conn)
    cal = _calendar(env)
    cal.assert_covers(st.as_of)
    if not cal.is_session(st.as_of):
        raise RunFailed("not_a_session", f"{st.as_of} is not a trading session")
    held = sorted({iid for p in st.snapshot.values() for iid, _ in p["holdings"]})
    watch = []
    for sym in st.settings.watchlist:
        row = env.conn.execute("SELECT instrument_id FROM instruments WHERE canonical_symbol=?", (sym,)).fetchone()
        if row:
            watch.append(int(row["instrument_id"]))
    tracked = sorted(set(held) | set(watch))
    info = repo.instrument_info(env.conn, tracked)
    manifest = env.store.load_manifest(st.accepted)
    base = env.store.read(manifest, "prices", ["instrument_id", "trade_date"], "source = ?", [PRIMARY_SOURCE])
    last = {int(i): str(g["trade_date"].max()) for i, g in base.groupby("instrument_id")} if len(base) else {}
    full, inc = [], {}
    for iid in tracked:
        if iid not in last:
            full.append(iid)
        else:
            inc[iid] = cal.shift_sessions(last[iid], st.settings.revision_overlap_sessions)
    plan = {"as_of": st.as_of, "tracked": tracked, "held": held, "full": full,
            "incremental": {str(k): v for k, v in inc.items()},
            "symbols": {str(i): info[i].yahoo for i in tracked if i in info},
            "accepted": st.accepted}
    st.plan = plan
    return plan


# ---- stage: fetch ----------------------------------------------------------------
def _chunks(xs: list, n: int) -> list[list]:
    return [xs[i:i + n] for i in range(0, len(xs), n)]


def _fetch_group(env: Env, st: RunCtx, symbols: list[str], start: str, purpose: str) -> list[str]:
    if not symbols:
        return []
    policy = RetryPolicy(retries=st.settings.retries, time_limit=st.settings.run_time_limit_seconds)

    def one(chunk: list[str]) -> list[str]:
        req = FetchRequest(PRIMARY_SOURCE, tuple(chunk), start, st.as_of, purpose)
        arts = call_with_retries(lambda: env.primary.fetch(req), policy, sleep=env.sleep, clock=env.clock)
        return [a.fetch_id for a in arts]

    ids: list[str] = []
    chunks = _chunks(sorted(symbols), CHUNK)
    with ThreadPoolExecutor(max_workers=st.settings.concurrent_fetches) as pool:
        futures = [pool.submit(one, c) for c in chunks]
        for fut in futures:
            _check(env, st)
            ids += fut.result()
    return ids


def _raw_ok(env: Env, ids: list[str]) -> bool:
    try:
        for i in ids:
            env.raw.load(i)  # re-verifies the checksum
        return True
    except Exception:  # noqa: BLE001 - any problem means "do not reuse"
        return False


def _map_symbols(env: Env, parsed_prices: pd.DataFrame, parsed_actions: pd.DataFrame, source: str
                 ) -> tuple[pd.DataFrame, pd.DataFrame]:
    resolve_id = repo.symbol_resolver(env.conn)
    def attach(df: pd.DataFrame, date_col: str) -> pd.DataFrame:
        if df.empty:
            return df.assign(instrument_id=pd.Series(dtype="int64"))
        ids = [resolve_id(source, s, d) for s, d in zip(df["symbol"], df[date_col], strict=True)]
        out = df.assign(instrument_id=ids)
        return out[out["instrument_id"].notna()].astype({"instrument_id": "int64"})
    return attach(parsed_prices, "trade_date"), attach(parsed_actions, "ex_date")


def _parse_primary(env: Env, fetch_ids: list[str]) -> tuple[pd.DataFrame, pd.DataFrame, bool]:
    prices, actions, present = [], [], True
    for fid in fetch_ids:
        art = env.raw.load(fid)
        parsed = env.primary.parse(art)
        p, a = _map_symbols(env, parsed.prices, parsed.actions, PRIMARY_SOURCE)
        prices.append(p.assign(fetch_id=fid, purpose=art.meta.get("request", {}).get("purpose", "incremental")))
        actions.append(a.assign(fetch_id=fid))
        present = present and bool(parsed.flags.get("actions_present", True))
    cat = lambda xs, cols: pd.concat(xs, ignore_index=True) if xs else pd.DataFrame({c: [] for c in cols})  # noqa: E731
    return cat(prices, PRICE_COLS + ["purpose"]), cat(actions, ACTION_COLS), present


def _action_keys(df: pd.DataFrame) -> set[tuple]:
    if df is None or df.empty:
        return set()
    return set(zip(df["instrument_id"].astype(int), df["ex_date"], df["type"], strict=True))


def stage_fetch(env: Env, st: RunCtx) -> dict:
    plan = st.plan
    syms = plan["symbols"]
    full = [int(i) for i in plan["full"]]
    inc = {int(k): v for k, v in plan["incremental"].items()}
    ids: list[str] = []
    ids += _fetch_group(env, st, [syms[str(i)] for i in full], st.settings.history_start, "full_history")
    if inc:
        ids += _fetch_group(env, st, [syms[str(i)] for i in inc], min(inc.values()), "incremental")
    # A corporate action we have not seen restates adjusted history: re-fetch that stock in full.
    base_actions = env.store.read(env.store.load_manifest(plan["accepted"]), "corporate_actions")
    known = _action_keys(base_actions)
    prices, actions, _ = _parse_primary(env, ids)
    if len(actions):
        keys = list(zip(actions["instrument_id"].astype(int), actions["ex_date"], actions["type"], strict=True))
        new_actions = actions[[k not in known for k in keys]]
    else:
        new_actions = actions
    restate = (sorted(({int(i) for i in new_actions["instrument_id"]} - set(full)) & set(inc))
               if len(new_actions) else [])
    if restate:
        ids += _fetch_group(env, st, [syms[str(i)] for i in restate], st.settings.history_start, "full_history")
    st.fetch_ids = ids
    st.full_history = set(full) | set(restate)
    return {"fetch_ids": ids, "full_history": sorted(st.full_history), "restated": restate}


# ---- stage: parse / candidate ------------------------------------------------------
def _reference_inputs(env: Env, st: RunCtx, tracked: set[int]) -> tuple[pd.DataFrame, dict[int, str]]:
    since = _calendar(env).shift_sessions(st.as_of, st.settings.reference_lookback_sessions)
    rows = env.conn.execute(
        "SELECT fetch_id FROM raw_artifacts WHERE source=? AND trade_date>=? AND trade_date<=? ORDER BY trade_date",
        (REFERENCE_SOURCE, since, st.as_of)).fetchall()
    sym_to_id = {r["symbol"]: int(r["instrument_id"]) for r in env.conn.execute(
        "SELECT instrument_id, symbol FROM symbol_map WHERE source=? AND valid_to IS NULL", (REFERENCE_SOURCE,))}
    no_actions = pd.DataFrame({"symbol": [], "ex_date": [], "type": [], "ratio": [], "cash_amount": []})
    frames: list[pd.DataFrame] = []
    isin: dict[int, str] = {}
    for r in rows:
        parsed = env.reference.parse(env.raw.load(r["fetch_id"]))
        p, _ = _map_symbols(env, parsed.prices, no_actions, REFERENCE_SOURCE)
        frames.append(p[p["instrument_id"].isin(tracked)].assign(fetch_id=r["fetch_id"]))
        for sym, code in parsed.isin.items():
            iid = sym_to_id.get(sym)
            if iid in tracked:
                isin[iid] = code
    if not frames:
        return pd.DataFrame({c: [] for c in PRICE_COLS}), isin
    ref = pd.concat(frames, ignore_index=True).drop_duplicates(["instrument_id", "trade_date"], keep="last")
    return ref, isin


def stage_candidate(env: Env, st: RunCtx, drop_rows: set[tuple[int, str]] | None = None) -> dict:
    plan = st.plan
    prices, actions, present = _parse_primary(env, st.fetch_ids)
    # drop incremental rows of stocks that were re-fetched in full: the full history supersedes them
    if len(prices) and st.full_history:
        keep = prices["purpose"].eq("full_history") | ~prices["instrument_id"].isin(st.full_history)
        prices = prices[keep]
        actions = actions[actions["fetch_id"].isin(set(prices["fetch_id"])) | ~actions["instrument_id"].isin(st.full_history)]
    dups = prices[prices.duplicated(["instrument_id", "trade_date"], keep=False)] if len(prices) else prices
    duplicate_keys = sorted({(int(i), d) for i, d in zip(dups["instrument_id"], dups["trade_date"], strict=True)}) \
        if len(dups) else []
    prices = prices.drop_duplicates(["instrument_id", "trade_date"], keep="last") if len(prices) else prices
    if drop_rows:
        mask = [(int(i), d) in drop_rows for i, d in zip(prices["instrument_id"], prices["trade_date"], strict=True)]
        prices = prices[[not m for m in mask]]
    prices = prices.assign(source=PRIMARY_SOURCE)
    actions = actions.assign(source=PRIMARY_SOURCE)
    ref, ref_isin = _reference_inputs(env, st, set(plan["tracked"]))
    ref = ref.assign(source=REFERENCE_SOURCE)
    manifest = env.store.load_manifest(plan["accepted"])
    base_tables = manifest["tables"]
    new_all = pd.concat([prices[PRICE_COLS[:5] + ["fetch_id", "source"]],
                         ref[PRICE_COLS[:5] + ["fetch_id", "source"]]], ignore_index=True) \
        if len(ref) else prices[PRICE_COLS[:5] + ["fetch_id", "source"]]
    full = sorted(st.full_history)
    refs_prices = env.store.merge_table("prices", base_tables.get("prices", []), new_all if len(new_all) else None,
                                        remove_instruments=full, remove_sources=[PRIMARY_SOURCE])
    refs_actions = env.store.merge_table("corporate_actions", base_tables.get("corporate_actions", []),
                                         actions[ACTION_COLS + ["fetch_id", "source"]] if len(actions) else None,
                                         remove_instruments=full, remove_sources=[PRIMARY_SOURCE])
    new_manifest = env.store.save_manifest({"prices": refs_prices, "corporate_actions": refs_actions,
                                            "source_comparisons": base_tables.get("source_comparisons", [])},
                                           plan["accepted"], st.run_id, utcnow())
    st.candidate = {"manifest": new_manifest, "new_prices": prices, "new_actions": actions, "reference": ref,
                    "reference_isin": ref_isin, "actions_present": present, "duplicate_keys": duplicate_keys}
    return {"data_version": new_manifest["data_version"], "new_price_rows": int(len(prices)),
            "new_reference_rows": int(len(ref)), "new_actions": int(len(actions))}


# ---- stage: quality -----------------------------------------------------------------
def _baseline(env: Env, st: RunCtx, table: str, lower: str | None) -> pd.DataFrame:
    manifest = env.store.load_manifest(st.plan["accepted"])
    if lower and table == "prices":
        return env.store.read(manifest, table, PRICE_COLS[:5] + ["fetch_id"],
                              "source = ? AND trade_date >= ?", [PRIMARY_SOURCE, lower])
    return env.store.read(manifest, table)


def _context(env: Env, st: RunCtx) -> CheckContext:
    plan, cand = st.plan, st.candidate
    cal = _calendar(env)
    lower = cal.shift_sessions(st.as_of, st.settings.window + st.settings.revision_overlap_sessions + 5)
    base_p = _baseline(env, st, "prices", lower)
    base_a = _baseline(env, st, "corporate_actions", None)
    base_last = dict(_last_dates(env, st))
    info = repo.instrument_info(env.conn, plan["tracked"])
    return CheckContext(
        settings=st.settings, as_of=st.as_of, calendar=cal, held=set(plan["held"]), tracked=set(plan["tracked"]),
        primary=cand["new_prices"][PRICE_COLS], reference=cand["reference"][PRICE_COLS] if len(cand["reference"]) else
        pd.DataFrame({c: [] for c in PRICE_COLS}),
        baseline_primary=base_p, baseline_reference=pd.DataFrame({c: [] for c in PRICE_COLS}),
        actions=cand["new_actions"][ACTION_COLS] if len(cand["new_actions"]) else pd.DataFrame({c: [] for c in ACTION_COLS}),
        baseline_actions=base_a[ACTION_COLS] if len(base_a) else pd.DataFrame({c: [] for c in ACTION_COLS}),
        baseline_last=base_last, full_history=set(st.full_history), duplicate_keys=cand["duplicate_keys"],
        instrument_isin={i: t.isin for i, t in info.items()}, reference_isin=cand["reference_isin"],
        actions_present=cand["actions_present"])


def _last_dates(env: Env, st: RunCtx):
    manifest = env.store.load_manifest(st.plan["accepted"])
    df = env.store.read(manifest, "prices", ["instrument_id", "trade_date"], "source = ?", [PRIMARY_SOURCE])
    if df.empty:
        return []
    return [(int(i), g["trade_date"].max()) for i, g in df.groupby("instrument_id")]


def stage_quality(env: Env, st: RunCtx) -> dict:
    ctx = _context(env, st)
    findings, comparisons = run_rules(ctx)
    decisions = repo.latest_decisions(env.conn)
    resolved = resolve(findings, decisions)
    # A rejected value is withheld: drop it, rebuild the candidate, and re-run the rules once.
    rejected = {(r.finding.instrument_id, r.finding.trade_date) for r in resolved
                if r.status == "rejected" and r.finding.instrument_id is not None and r.finding.trade_date}
    if rejected:
        stage_candidate(env, st, drop_rows=rejected)
        ctx = _context(env, st)
        findings, comparisons = run_rules(ctx)
        resolved = resolve(findings, decisions)
    st.findings, st.resolved = findings, resolved
    st.auto_non_sessions = list(ctx.auto_non_sessions)
    st.candidate["comparisons"] = comparisons
    _attach_comparisons(env, st, comparisons)
    return {"findings": [finding_to_dict(f) for f in findings],
            "statuses": {r.fingerprint: r.status for r in resolved},
            "auto_non_sessions": st.auto_non_sessions}


def _attach_comparisons(env: Env, st: RunCtx, comparisons: pd.DataFrame) -> None:
    """Keep the evidence of every cross-source comparison inside the data version itself."""
    if comparisons is None or not len(comparisons):
        return
    tables = dict(st.candidate["manifest"]["tables"])
    tables["source_comparisons"] = env.store.merge_table("source_comparisons", tables.get("source_comparisons", []),
                                                          comparisons)
    st.candidate["manifest"] = env.store.save_manifest(tables, st.plan["accepted"], st.run_id, utcnow())


def _persist_findings(env: Env, st: RunCtx) -> None:
    for r in st.resolved:
        f = r.finding
        env.conn.execute(
            "INSERT INTO quality_findings(run_id, fingerprint, rule, severity, instrument_id, trade_date, detail_json) "
            "VALUES (?,?,?,?,?,?,?)",
            (st.run_id, f.fingerprint, f.rule_id, f.severity.name, f.instrument_id, f.trade_date,
             json.dumps({**f.detail, "status": r.status}, sort_keys=True, default=str)))


# ---- stage: compute -----------------------------------------------------------------
def stage_compute(env: Env, st: RunCtx) -> dict:
    cal = effective_calendar(_calendar(env), st.auto_non_sessions)
    manifest = st.candidate["manifest"]
    out_dir = env.dir.results / st.run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {}
    for pid, snap in sorted(st.snapshot.items()):
        held = {iid for iid, _ in snap["holdings"]}
        state, reasons = gate(st.resolved, held)
        if state != "passed":
            st.outcomes[pid] = {"state": state, "reasons": reasons}
            summary[str(pid)] = state
            continue
        ids = sorted(held)
        placeholders = ",".join("?" for _ in ids)
        prices = env.store.read(manifest, "prices", PRICE_COLS[:5], f"source = ? AND instrument_id IN ({placeholders})",
                                [PRIMARY_SOURCE, *ids])
        comp = compute_portfolio(prices, snap["holdings"], st.as_of, st.settings, cal)
        if comp.status != "ok":
            st.outcomes[pid] = {"state": "blocked", "reasons": [{"rule": comp.status, **r} for r in comp.reasons]}
            summary[str(pid)] = "blocked"
            continue
        meta = {"run_id": st.run_id, "portfolio_id": pid, "holdings_version": snap["version"],
                "data_version": manifest["data_version"], "settings_version": st.settings_version,
                "model_version": st.settings.model_version, "challenger_version": st.settings.fhs_version,
                "code_commit": env.code_commit}
        body = result_body(comp, meta)
        path = out_dir / f"portfolio={pid}.json"
        write_json_atomic(path, body, readonly=True)
        st.result_files[pid] = path.name
        st.outcomes[pid] = {"state": OutcomeState.PASSED, "reasons": []}
        summary[str(pid)] = "computed"
    return {"outcomes": summary}


# ---- stage: verify ------------------------------------------------------------------
def stage_verify(env: Env, st: RunCtx) -> dict:
    env.store.verify_manifest(st.candidate["manifest"])
    for pid, name in st.result_files.items():
        body = read_json(env.dir.results / st.run_id / name)
        if body["meta"]["as_of_date"] != st.as_of:
            raise VerificationFailed(f"portfolio {pid}: result as-of {body['meta']['as_of_date']} != run {st.as_of}")
        if not body["risk"]:
            raise VerificationFailed(f"portfolio {pid}: no risk rows")
        for r in body["risk"]:
            if r["observations"] <= 0 or (r["tail_count"] is not None and r["tail_count"] < 0):
                raise VerificationFailed(f"portfolio {pid}: bad counts in {r['metric']}")
        if abs(sum(body["weights"].values()) - 1.0) > 1e-9:
            raise VerificationFailed(f"portfolio {pid}: weights do not sum to 1")
    return {"verified_portfolios": sorted(st.result_files), "data_version": st.candidate["manifest"]["data_version"]}


# ---- stage: publish -----------------------------------------------------------------
def _newer_published(env: Env, portfolio_id: int, as_of: str) -> bool:
    return env.conn.execute(
        "SELECT 1 FROM current_publication c JOIN publications p USING(publication_id) JOIN runs r ON r.run_id=p.run_id "
        "WHERE c.portfolio_id=? AND r.as_of_date > ?", (portfolio_id, as_of)).fetchone() is not None


def stage_publish(env: Env, st: RunCtx) -> dict:
    dv = st.candidate["manifest"]["data_version"]
    open_issues = [r for r in st.resolved if r.status in ("blocked", "unresolved")]
    advance = st.mode == "normal" and not open_issues
    published = []
    with tx(env.conn):
        _persist_findings(env, st)
        env.conn.execute("INSERT OR IGNORE INTO data_versions(data_version, parent, run_id, mode, accepted, created_at) "
                         "VALUES (?,?,?,?,?,?)", (dv, st.plan["accepted"], st.run_id, st.mode, int(advance), utcnow()))
        if advance:
            env.conn.execute("UPDATE data_versions SET accepted=1 WHERE data_version=?", (dv,))
            repo.set_accepted_version(env.conn, dv)
            for d in st.auto_non_sessions:  # remember automatic holidays so later runs treat them the same way
                env.conn.execute("INSERT OR IGNORE INTO calendar_overrides VALUES (?,?,?,?)",
                                 (d, 0, "automatic: no tracked stock traded", utcnow()))
        for pid, snap in sorted(st.snapshot.items()):
            out = st.outcomes.get(pid, {"state": OutcomeState.BLOCKED, "reasons": [{"rule": "not_computed"}]})
            row = env.conn.execute("SELECT holdings_version, auto_publish FROM portfolios WHERE portfolio_id=?",
                                   (pid,)).fetchone()
            state, detail = out["state"], {"reasons": out["reasons"], "result_file": st.result_files.get(pid)}
            if row is None or int(row["holdings_version"]) != snap["version"]:
                state = OutcomeState.SUPERSEDED  # holdings edited while the run was working
            elif state == OutcomeState.PASSED and _newer_published(env, pid, st.as_of):
                state = OutcomeState.SUPERSEDED  # never replace a newer published result with an older one
                detail["reasons"] = [{"rule": "newer_result_published", "reason": "a more recent result is already published"}]
            elif state == OutcomeState.PASSED and st.mode == "normal" and row["auto_publish"] \
                    and not st.settings.manual_approval:
                cur = env.conn.execute(
                    "INSERT INTO publications(portfolio_id, run_id, action, published_at, actor, note) "
                    "VALUES (?,?,?,?,?,?)", (pid, st.run_id, "auto", utcnow(), "system", None))
                env.conn.execute("INSERT INTO current_publication(portfolio_id, publication_id) VALUES (?,?) "
                                 "ON CONFLICT(portfolio_id) DO UPDATE SET publication_id=excluded.publication_id",
                                 (pid, cur.lastrowid))
                state = OutcomeState.PUBLISHED
                published.append(pid)
            env.conn.execute("INSERT OR REPLACE INTO portfolio_outcomes VALUES (?,?,?,?,?)",
                             (st.run_id, pid, snap["version"], state, json.dumps(detail, sort_keys=True, default=str)))
            st.outcomes[pid]["state"] = state
        env.conn.execute("UPDATE runs SET data_version=? WHERE run_id=?", (dv, st.run_id))
    return {"data_version": dv, "baseline_advanced": advance, "published": published}


# ---- driver ---------------------------------------------------------------------------
def execute_run(env: Env, run_id: str) -> str:
    """Execute one already-claimed (state='running') run. Returns the final state."""
    run = env.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    sv, settings = repo.get_settings(env.conn)
    if run["settings_version"] is not None and int(run["settings_version"]) != sv:
        sv_row = env.conn.execute("SELECT body_json FROM settings_versions WHERE version=?",
                                  (run["settings_version"],)).fetchone()
        if sv_row:
            sv, settings = int(run["settings_version"]), Settings(**json.loads(sv_row["body_json"]))
    st = RunCtx(run, settings, sv)
    try:
        plan = _step(env, st, "plan", _hash({"run": run_id}), lambda: stage_plan(env, st))
        st.plan = plan
        fetch_in = _hash({"plan": plan, "settings": {"start": settings.history_start}})
        out = _step(env, st, "fetch", fetch_in, lambda: stage_fetch(env, st), lambda o: _raw_ok(env, o["fetch_ids"]))
        st.fetch_ids, st.full_history = out["fetch_ids"], set(out["full_history"])
        cand_in = _hash({"fetch": out["fetch_ids"], "accepted": plan["accepted"],
                         "ref": [r["fetch_id"] for r in env.conn.execute(
                             "SELECT fetch_id FROM raw_artifacts WHERE source=?", (REFERENCE_SOURCE,)).fetchall()]})
        cand_out = _step(env, st, "candidate", cand_in, lambda: stage_candidate(env, st))
        _step(env, st, "quality", _hash({"c": cand_out, "d": st.decision_cursor, "s": sv}), lambda: stage_quality(env, st))
        _step(env, st, "compute", _hash({"q": run_id}), lambda: stage_compute(env, st))
        _step(env, st, "verify", _hash({"v": run_id}), lambda: stage_verify(env, st))
        _step(env, st, "publish", _hash({"p": run_id}), lambda: stage_publish(env, st))
        _finish(env, run_id, RunState.COMPLETED)
        audit(env.conn, "system", "run_completed", run_id, {"reused": st.reused})
        return RunState.COMPLETED
    except RunCancelled:
        _finish(env, run_id, RunState.CANCELLED, "cancelled", "cancelled by request")
        return RunState.CANCELLED
    except NotYetAvailable as err:
        _finish(env, run_id, RunState.FAILED, "not_yet_available", str(err))
    except SourceError as err:
        code = "schema_changed" if isinstance(err, SchemaChanged) else type(err).__name__
        _finish(env, run_id, RunState.FAILED, code, str(err))
    except RunFailed as err:
        _finish(env, run_id, RunState.FAILED, err.code, str(err))
    except VerificationFailed as err:
        _finish(env, run_id, RunState.FAILED, "verification_failed", str(err))
    except Exception as err:  # noqa: BLE001 - unexpected: record, never publish
        _finish(env, run_id, RunState.FAILED, "internal_error", f"{type(err).__name__}: {err}")
    return RunState.FAILED


def _finish(env: Env, run_id: str, state: str, code: str | None = None, message: str | None = None) -> None:
    if env.conn.in_transaction:
        env.conn.execute("ROLLBACK")
    env.conn.execute("UPDATE runs SET state=?, finished_at=?, error_code=?, error_message=? WHERE run_id=?",
                     (state, utcnow(), code, message, run_id))
