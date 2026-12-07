"""Data quality rules. Each rule is a pure function of a CheckContext.

Severity meaning (see resolution.py): INFO/WARN never gate; HOLD gates affected
portfolios until a person decides; BLOCK cannot be accepted by anyone.
Rule ids and versions go into every finding fingerprint, so changing a rule's
logic means bumping its version, which re-opens old decisions on purpose.
"""
from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pandas as pd

from ..domain.types import Finding, Severity
from .context import CheckContext

Rule = Callable[[CheckContext], list[Finding]]


def _r(x: float, nd: int = 6) -> float:
    return round(float(x), nd)


# ---- structural ----------------------------------------------------------
def duplicate_keys(ctx: CheckContext) -> list[Finding]:
    return [Finding("duplicate_key", 1, Severity.BLOCK, int(i), d, {"source": "yahoo"})
            for i, d in sorted(ctx.duplicate_keys)]


def non_positive_price(ctx: CheckContext) -> list[Finding]:
    out = []
    for df, label in ((ctx.primary, "primary"), (ctx.reference, "reference")):
        if df.empty:
            continue
        bad = df[(df["close_source"] <= 0) | (df["close_adj"].fillna(1) <= 0) | df["close_source"].isna()]
        for r in bad.itertuples():
            out.append(Finding("non_positive_price", 1, Severity.BLOCK, int(r.instrument_id), r.trade_date,
                               {"source": label, "close_source": None if pd.isna(r.close_source) else _r(r.close_source)}))
    return out


def actions_missing(ctx: CheckContext) -> list[Finding]:
    if ctx.actions_present:
        return []
    return [Finding("actions_missing", 1, Severity.HOLD, None, ctx.as_of,
                    {"reason": "source response carried no corporate-action fields"})]


# ---- sessions --------------------------------------------------------------
def market_gap_dates(ctx: CheckContext) -> tuple[list[str], list[str]]:
    """(auto_non_sessions, hold_dates): weekday sessions where NO tracked instrument has a price.

    Old gaps are treated as market holidays automatically; recent ones need a person,
    because a recent gap may be a source outage rather than a holiday.
    """
    if not ctx.tracked:
        return [], []
    have = pd.concat([ctx.baseline_primary[["instrument_id", "trade_date"]],
                      ctx.primary[["instrument_id", "trade_date"]]])
    if have.empty:
        return [], []
    first = have["trade_date"].min()
    dates_with_data = set(have["trade_date"])
    window_sessions = ctx.calendar.sessions(first, ctx.as_of)
    auto, hold = [], []
    cutoff = ctx.calendar.shift_sessions(ctx.as_of, ctx.settings.auto_holiday_age_sessions)
    for d in window_sessions:
        if d in dates_with_data or d >= ctx.as_of:
            continue
        # a gap only counts when data exists on both sides of it
        if d < first or not any(x > d for x in dates_with_data):
            continue
        (auto if d <= cutoff else hold).append(d)
    return auto, hold


def market_closed_candidate(ctx: CheckContext) -> list[Finding]:
    auto, hold = market_gap_dates(ctx)
    out = [Finding("market_closed_candidate", 1, Severity.INFO, None, d, {"treated_as": "holiday"}) for d in auto]
    out += [Finding("market_closed_candidate", 1, Severity.HOLD, None, d,
                    {"treated_as": "needs_confirmation", "message": "no tracked stock traded; holiday or outage?"})
            for d in hold]
    ctx.auto_non_sessions = auto
    return out


def missing_session(ctx: CheckContext) -> list[Finding]:
    """A held or tracked stock lacks a price on a session where the market traded."""
    auto, hold = market_gap_dates(ctx)
    skip = set(auto) | set(hold)
    combined = pd.concat([ctx.baseline_primary, ctx.primary]).drop_duplicates(["instrument_id", "trade_date"], keep="last")
    if combined.empty:
        return []
    traded_dates = set(combined["trade_date"]) - skip
    out = []
    start_floor = ctx.calendar.shift_sessions(ctx.as_of, ctx.settings.window + ctx.settings.revision_overlap_sessions)
    for iid, g in combined.groupby("instrument_id"):
        if int(iid) not in ctx.tracked:
            continue
        have = set(g["trade_date"])
        first = max(min(have), start_floor)
        sessions = [d for d in ctx.calendar.sessions(first, ctx.as_of) if d not in skip]
        for d in sessions:
            if d not in have and d in traded_dates:
                out.append(Finding("missing_session", 1, Severity.HOLD, int(iid), d, {}))
    return out


def stale_price(ctx: CheckContext) -> list[Finding]:
    n = ctx.settings.stale_price_sessions
    combined = pd.concat([ctx.baseline_primary, ctx.primary]).drop_duplicates(["instrument_id", "trade_date"], keep="last")
    out = []
    for iid, g in combined.groupby("instrument_id"):
        g = g.sort_values("trade_date").tail(n)
        if len(g) == n and g["close_source"].nunique() == 1:
            out.append(Finding("stale_price", 1, Severity.WARN, int(iid), str(g["trade_date"].iloc[-1]),
                               {"sessions": n, "close": _r(g["close_source"].iloc[0])}))
    return out


# ---- values --------------------------------------------------------------
def _action_days(ctx: CheckContext) -> set[tuple[int, str]]:
    frames = [f for f in (ctx.actions, ctx.baseline_actions) if f is not None and not f.empty]
    if not frames:
        return set()
    a = pd.concat(frames)
    return set(zip(a["instrument_id"].astype(int), a["ex_date"], strict=True))


def unexplained_move(ctx: CheckContext) -> list[Finding]:
    thr = ctx.settings.unexplained_move_threshold
    actions = _action_days(ctx)
    combined = pd.concat([ctx.baseline_primary, ctx.primary]).drop_duplicates(["instrument_id", "trade_date"], keep="last")
    out = []
    for iid, g in combined.sort_values("trade_date").groupby("instrument_id"):
        g = g.reset_index(drop=True)
        series = g["close_adj"].where(g["close_adj"].notna(), g["close_source"])
        ret = series / series.shift(1) - 1
        floor = ctx.baseline_last.get(int(iid))
        for i in np.flatnonzero(ret.abs().to_numpy() > thr):
            d = g["trade_date"].iloc[i]
            if int(iid) not in ctx.full_history and floor is not None and d <= floor:
                continue  # already accepted history
            if (int(iid), d) in actions:
                continue
            out.append(Finding("unexplained_move", 1, Severity.HOLD, int(iid), d,
                               {"return": _r(ret.iloc[i], 4), "threshold": thr}))
    return out


def revision(ctx: CheckContext) -> list[Finding]:
    """Accepted history changed at the source without a corporate action to explain it."""
    if ctx.baseline_primary.empty or ctx.primary.empty:
        return []
    tol = ctx.settings.rounding_tolerance
    old = ctx.baseline_primary[~ctx.baseline_primary["instrument_id"].isin(ctx.full_history)]
    m = old.merge(ctx.primary, on=["instrument_id", "trade_date"], suffixes=("_old", "_new"))
    out = []
    for r in m.itertuples():
        for col in ("close_source", "close_adj"):
            o, n = getattr(r, f"{col}_old"), getattr(r, f"{col}_new")
            if pd.isna(o) or pd.isna(n):
                continue
            rel = abs(n - o) / abs(o) if o else float("inf")
            if rel > tol:
                out.append(Finding("revision", 1, Severity.HOLD, int(r.instrument_id), r.trade_date,
                                   {"field": col, "old": _r(o), "new": _r(n)}))
    return out


def history_restated(ctx: CheckContext) -> list[Finding]:
    return [Finding("history_restated", 1, Severity.INFO, int(i), ctx.as_of,
                    {"reason": "new corporate action; full adjusted history re-fetched"})
            for i in sorted(ctx.full_history)]


# ---- cross-source ---------------------------------------------------------
def as_traded_factor(actions: pd.DataFrame, iid: int, trade_date: str) -> float:
    """Product of split ratios with ex_date after trade_date (restores the as-traded close)."""
    if actions is None or actions.empty:
        return 1.0
    a = actions[(actions["instrument_id"] == iid) & (actions["type"] == "split") & (actions["ex_date"] > trade_date)]
    return float(a["ratio"].prod()) if len(a) else 1.0


def compare_sources(ctx: CheckContext) -> tuple[pd.DataFrame, list[Finding]]:
    """Return (comparison rows, findings). Reference carries as-traded closes."""
    if ctx.reference.empty:
        return pd.DataFrame(columns=["instrument_id", "trade_date", "field", "primary_value",
                                     "reference_value", "factor", "relative_diff", "outcome"]), []
    prim = pd.concat([ctx.baseline_primary, ctx.primary]).drop_duplicates(["instrument_id", "trade_date"], keep="last")
    acts = pd.concat([f for f in (ctx.actions, ctx.baseline_actions) if f is not None and not f.empty]) \
        if any(f is not None and not f.empty for f in (ctx.actions, ctx.baseline_actions)) else pd.DataFrame()
    m = prim.merge(ctx.reference, on=["instrument_id", "trade_date"], suffixes=("_p", "_r"))
    rows, findings = [], []
    sev = Severity.HOLD if ctx.settings.reference_policy == "hold" else Severity.WARN
    for r in m.itertuples():
        factor = as_traded_factor(acts, int(r.instrument_id), r.trade_date)
        p_at = r.close_source_p * factor
        ref = r.close_source_r
        rel = abs(p_at - ref) / ref if ref else float("inf")
        if rel <= ctx.settings.rounding_tolerance:
            outcome = "match"
        elif rel <= ctx.settings.source_mismatch_threshold:
            outcome = "within_threshold"
        else:
            outcome = "mismatch"
            findings.append(Finding("source_mismatch", 1, sev, int(r.instrument_id), r.trade_date,
                                    {"primary_as_traded": _r(p_at), "reference": _r(ref), "factor": _r(factor),
                                     "relative_diff": _r(rel, 5)}))
        rows.append({"instrument_id": int(r.instrument_id), "trade_date": r.trade_date, "field": "close",
                     "primary_value": float(p_at), "reference_value": float(ref), "factor": float(factor),
                     "relative_diff": float(rel), "outcome": outcome})
    return pd.DataFrame(rows), findings


def isin_mismatch(ctx: CheckContext) -> list[Finding]:
    out = []
    for iid, ref_isin in ctx.reference_isin.items():
        mine = ctx.instrument_isin.get(iid)
        if mine and ref_isin and mine != ref_isin:
            out.append(Finding("isin_mismatch", 1, Severity.HOLD, int(iid), ctx.as_of,
                               {"stored": mine, "reference": ref_isin}))
    return out


RULES: list[Rule] = [duplicate_keys, non_positive_price, actions_missing, market_closed_candidate,
                     missing_session, stale_price, unexplained_move, revision, history_restated, isin_mismatch]


def run_rules(ctx: CheckContext) -> tuple[list[Finding], pd.DataFrame]:
    findings: list[Finding] = []
    for rule in RULES:
        findings += rule(ctx)
    comparisons, mismatch = compare_sources(ctx)
    findings += mismatch
    seen, unique = set(), []
    for f in findings:
        if f.fingerprint not in seen:
            seen.add(f.fingerprint)
            unique.append(f)
    return unique, comparisons
