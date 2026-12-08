"""Pure shaping helpers for the Streamlit pages: no Streamlit, no SQL, no I/O.

Kept separate so every number the dashboard shows can be unit-tested without a
browser. Values are stored as float64 fractions; rounding happens only here.
"""
from __future__ import annotations

import csv
import io
import re

import numpy as np
import pandas as pd

from ..domain.errors import ValidationFailed

METRIC_LABELS = {
    "var_hist": "VaR, historical",
    "cvar_hist": "Expected shortfall, historical",
    "var_normal": "VaR, normal",
    "var_fhs": "VaR, filtered historical",
    "cvar_fhs": "Expected shortfall, filtered historical",
    "vol_rolling_1d": "Volatility, rolling (1 day)",
    "vol_rolling_ann": "Volatility, rolling (annualised)",
    "vol_ewma_1d": "Volatility, EWMA (1 day)",
    "vol_ewma_ann": "Volatility, EWMA (annualised)",
}

STATE_LABELS = {
    "published": "Published",
    "passed": "Waiting for your approval",
    "awaiting_review": "Held for review",
    "blocked": "Blocked",
    "rejected": "Rejected",
    "superseded": "Superseded by a holdings change",
    None: "Not run yet",
}

_LINE = re.compile(r"^\s*([A-Za-z0-9&-]{1,20})\s*[,;:\t ]\s*([0-9]+)\s*$")


# ---- holdings input ----------------------------------------------------------
def parse_holdings_text(text: str) -> dict[str, int]:
    """One holding per line: `SYMBOL, quantity` (comma, tab, colon or space). Blank lines and # comments skipped."""
    out: dict[str, int] = {}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = _LINE.match(line)
        if not m:
            raise ValidationFailed(f"line {n}: expected 'SYMBOL, quantity', got {raw.strip()!r}")
        sym = m.group(1).upper()
        if sym in out:
            raise ValidationFailed(f"line {n}: {sym} appears twice")
        out[sym] = int(m.group(2))
    if not out:
        raise ValidationFailed("no holdings found")
    return out


def parse_holdings_csv(payload: bytes, max_bytes: int = 1_000_000) -> dict[str, int]:
    """CSV with a header containing `symbol` and `quantity` (or `qty`) columns, any order, any case."""
    if len(payload) > max_bytes:
        raise ValidationFailed("holdings file is larger than 1 MB")
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as err:
        raise ValidationFailed("holdings file must be UTF-8 text") from err
    reader = csv.DictReader(io.StringIO(text))
    cols = {c.strip().lower(): c for c in (reader.fieldnames or [])}
    sym_col = cols.get("symbol")
    qty_col = cols.get("quantity") or cols.get("qty")
    if not sym_col or not qty_col:
        raise ValidationFailed("CSV needs 'symbol' and 'quantity' columns")
    lines = [f"{(row[sym_col] or '').strip()}, {(row[qty_col] or '').strip()}" for row in reader]
    return parse_holdings_text("\n".join(lines))


def holdings_from_editor(df: pd.DataFrame) -> dict[str, int]:
    """Rows from st.data_editor (symbol, quantity). Empty rows are ignored."""
    lines = []
    for _, r in df.iterrows():
        sym = "" if pd.isna(r.get("symbol")) else str(r["symbol"]).strip()
        qty = r.get("quantity")
        if not sym and (qty is None or pd.isna(qty)):
            continue
        if qty is None or pd.isna(qty) or float(qty) != int(qty):
            raise ValidationFailed(f"{sym or 'a row'}: quantity must be a whole number")
        lines.append(f"{sym}, {int(qty)}")
    return parse_holdings_text("\n".join(lines))


def holdings_frame(holdings: list[tuple[str, int]] | dict[str, int]) -> pd.DataFrame:
    items = list(holdings.items()) if isinstance(holdings, dict) else list(holdings)
    return pd.DataFrame(items, columns=["symbol", "quantity"]).astype({"symbol": "object", "quantity": "int64"})


# ---- results -----------------------------------------------------------------
def _label(metric: str) -> str:
    return METRIC_LABELS.get(metric, metric)


def _conf(c) -> str:
    return "" if c is None or (isinstance(c, float) and np.isnan(c)) else f"{c:.0%}"


def risk_table(rows: list[dict]) -> pd.DataFrame:
    """Risk rows -> display table. Value column stays numeric (a fraction) for formatting by the page."""
    if not rows:
        return pd.DataFrame(columns=["Measure", "Confidence", "Value", "Observations", "Tail count", "Model", "Status"])
    df = pd.DataFrame(rows)
    out = pd.DataFrame({
        "Measure": df["metric"].map(_label),
        "Confidence": df["confidence"].map(_conf),
        "Value": df["value"].astype("float64"),
        "Observations": df["observations"],
        "Tail count": df["tail_count"].astype("Int64") if "tail_count" in df else pd.NA,
        "Model": df["model_version"],
        "Status": df["status"],
    })
    return out


def find_risk(rows: list[dict], metric: str, confidence: float | None = None) -> dict | None:
    for r in rows:
        if r["metric"] == metric and (r.get("confidence") == confidence or
                                      (confidence is not None and r.get("confidence") is not None and
                                       abs(r["confidence"] - confidence) < 1e-12)):
            return r
    return None


def headline(rows: list[dict]) -> list[dict]:
    """The few numbers shown as tiles: label, metric, confidence, value (fraction), help text."""
    out = []
    for metric, conf, label in (("var_hist", 0.95, "1-day VaR 95%"), ("var_hist", 0.99, "1-day VaR 99%"),
                                ("cvar_hist", 0.95, "1-day expected shortfall 95%"),
                                ("vol_ewma_ann", None, "Volatility (EWMA, annualised)")):
        r = find_risk(rows, metric, conf)
        if r is None:
            continue
        tail = f", {r['tail_count']} tail days" if r.get("tail_count") is not None else ""
        out.append({"label": label, "metric": metric, "confidence": conf, "value": float(r["value"]),
                    "help": f"{r['observations']} observations{tail}; model {r['model_version']}"})
    return out


def money(fraction: float | None, portfolio_value: float | None) -> str:
    """A loss fraction expressed in rupees of the portfolio's value."""
    if fraction is None or portfolio_value is None:
        return ""
    return f"₹{fraction * portfolio_value:,.0f}"


def weights_frame(weights: dict[str, float], symbols: dict[int, str]) -> pd.DataFrame:
    rows = [(symbols.get(int(k), f"#{k}"), float(v)) for k, v in weights.items()]
    return pd.DataFrame(rows, columns=["symbol", "weight"]).sort_values("weight", ascending=False, ignore_index=True)


def cumulative_series(series_tail: dict[str, float]) -> pd.DataFrame:
    """Daily portfolio returns -> growth of 1 over the window shown."""
    if not series_tail:
        return pd.DataFrame(columns=["Growth of 1"])
    s = pd.Series(series_tail, dtype="float64").sort_index()
    s.index = pd.to_datetime(s.index)
    return (1 + s).cumprod().to_frame("Growth of 1")


def backtest_table(rows: list[dict]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    return pd.DataFrame({
        "Model": df["model_version"], "Confidence": df["confidence"].map(_conf), "Test days": df["test_days"],
        "Breaches": df["breaches"], "Expected": df["expected_breaches"].astype("float64").round(1),
        "Kupiec p": df["kupiec_p"], "Christoffersen p": df["christoffersen_p"], "Status": df["status"],
    })


def compare_risk(current: list[dict] | None, proposed: list[dict]) -> pd.DataFrame:
    """What-if: proposed vs currently published, matched on (metric, confidence, model)."""
    def key(r: dict) -> tuple:
        return (r["metric"], None if r.get("confidence") is None else round(float(r["confidence"]), 6), r["model_version"])

    cur = {key(r): float(r["value"]) for r in (current or [])}
    rows = []
    for r in proposed:
        k = key(r)
        c = cur.get(k)
        rows.append({"Measure": _label(r["metric"]), "Confidence": _conf(r.get("confidence")),
                     "Current": c, "Proposed": float(r["value"]),
                     "Change": None if c is None else float(r["value"]) - c, "Model": r["model_version"]})
    return pd.DataFrame(rows, columns=["Measure", "Confidence", "Current", "Proposed", "Change", "Model"])


# ---- reviews -----------------------------------------------------------------
def finding_summary(f: dict) -> str:
    sym = f.get("canonical_symbol") or "source-wide"
    date = f.get("trade_date") or ""
    return f"{f['severity']} · {f['rule']} · {sym} {date}".strip()


def finding_evidence(detail: dict) -> pd.DataFrame:
    """Flatten a finding's detail into label/value rows, so both source values are visible side by side."""
    rows = []
    for k, v in sorted(detail.items()):
        if isinstance(v, float):
            v = f"{v:.6g}"
        elif isinstance(v, (dict, list)):
            v = str(v)
        rows.append((k.replace("_", " "), v))
    return pd.DataFrame(rows, columns=["Field", "Value"])


def needs_decision(f: dict) -> bool:
    return f.get("severity") == "HOLD" and not f.get("decision")


# ---- settings and health -------------------------------------------------------
# Settings the page lets a person edit, in the order shown. Model internals (EWMA, rounding,
# overlap windows) stay out of the form: they change model versions and belong in a reviewed change.
EDITABLE_SETTINGS = (
    "schedule_time", "schedule_paused", "manual_approval",
    "confidence_levels", "window", "live_var_model",
    "unexplained_move_threshold", "source_mismatch_threshold", "stale_price_sessions", "reference_policy",
    "retries", "concurrent_fetches", "watchlist",
)


def parse_levels(text: str) -> list[float]:
    """'95, 99' or '0.95 0.99' -> [0.95, 0.99]. Whole numbers above 1 are read as percentages."""
    out = []
    for tok in re.split(r"[,\s;]+", text.strip()):
        if not tok:
            continue
        try:
            v = float(tok.rstrip("%"))
        except ValueError as err:
            raise ValidationFailed(f"confidence level {tok!r} is not a number") from err
        out.append(v / 100 if v > 1 else v)
    if not out:
        raise ValidationFailed("give at least one confidence level")
    return out


def format_levels(levels: list[float]) -> str:
    return ", ".join(f"{c * 100:g}" for c in levels)


def parse_watchlist(text: str) -> list[str]:
    return [t.upper() for t in re.split(r"[,\s;]+", text.strip()) if t]


def settings_changes(current: dict, edited: dict) -> dict:
    """Only the editable fields whose value actually differs, so the audit trail names real changes."""
    out = {}
    for k in EDITABLE_SETTINGS:
        if k not in edited:
            continue
        new, old = edited[k], current.get(k)
        if isinstance(new, float) and isinstance(old, (int, float)) and abs(new - old) < 1e-12:
            continue
        if isinstance(new, list) and isinstance(old, list) and sorted(new) == sorted(old):
            continue
        if new != old:
            out[k] = new
    return out


def describe_change(changes: dict) -> str:
    return ", ".join(f"{k.replace('_', ' ')} → {v}" for k, v in changes.items()) or "no change"


def format_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:,.0f} {unit}" if unit == "B" else f"{size:,.1f} {unit}"
        size /= 1024
    return f"{size:,.1f} GB"


def age_text(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    s = max(0, int(seconds))
    if s < 90:
        return f"{s} s ago"
    if s < 90 * 60:
        return f"{s // 60} min ago"
    if s < 36 * 3600:
        return f"{s // 3600} h ago"
    return f"{s // 86400} days ago"


def freshness_frame(stocks: list[dict]) -> pd.DataFrame:
    cols = ["Symbol", "Source", "Latest price", "Sessions behind"]
    if not stocks:
        return pd.DataFrame(columns=cols)
    return pd.DataFrame([(s["symbol"], s["source"], s["last_trade_date"], s["sessions_behind"]) for s in stocks],
                        columns=cols)


def stale_stocks(stocks: list[dict], limit: int) -> list[str]:
    """Primary-source stocks at least `limit` sessions behind the latest session."""
    return sorted({s["symbol"] for s in stocks if s["source"] == "yahoo" and s["sessions_behind"] >= limit})


BACKUP_WARN_DAYS = 7


def health_warnings(h: dict, fresh: dict, schedule: dict) -> list[str]:
    """Plain-language problems for the top of the Settings and health page, most urgent first."""
    out = []
    if not h["worker_alive"]:
        out.append("No worker is running, so scheduled and queued runs will wait. Start it with `risk-worker`.")
    if h.get("heartbeat_stale"):
        out.append(f"The run in progress has not reported for {age_text(h.get('heartbeat_age_seconds'))}; "
                   "the worker may have stopped. It is recovered when the worker restarts.")
    if schedule["paused"]:
        out.append("The schedule is paused. Run now still works from the Runs page.")
    stale = stale_stocks(fresh["stocks"], fresh["stale_after_sessions"])
    if stale:
        out.append(f"Prices are {fresh['stale_after_sessions']}+ sessions old for: {', '.join(stale)}.")
    if fresh["accepted_data_version"] is None:
        out.append("No accepted data yet. Run the pipeline from the Runs page.")
    if h.get("backup_age_days") is None:
        out.append("There is no backup of this data directory yet.")
    elif h["backup_age_days"] > BACKUP_WARN_DAYS:
        out.append(f"The last backup is {h['backup_age_days']:.0f} days old.")
    return out
