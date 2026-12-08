"""Known errors in Yahoo's corporate-action records, and their corrections.

Yahoo back-adjusts its `Close` by the true split/bonus factor, but its split
*event* can understate a combined action. BAJFINANCE on 2025-06-16 (face value
split 2 -> 1 plus a 4:1 bonus, x10 in all) is recorded by Yahoo as `2:1`, so
rebuilding as-traded closes from Yahoo's ratio is 5x off. The NSE bhavcopy for
2025-06-13 closes BAJFINANCE at 9331.00; Yahoo's back-adjusted close that day
is 933.10, so the true factor is 10 (see docs/data-trial.md).

Each entry fixes ONE recorded event and only while Yahoo still reports the
recorded wrong ratio. If Yahoo later fixes its data, or reports some other
ratio, the entry no longer applies and the event passes through unchanged
(`stale_corrections` in the parse flags says so), so a correction can never be
applied twice or on top of a different error.

Add an entry only with evidence: the bhavcopy closes either side of the ex-date
or the exchange's corporate-action notice.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

CORRECTIONS_VERSION = 1


@dataclass(frozen=True)
class SplitCorrection:
    symbol: str  # source symbol, e.g. "BAJFINANCE.NS"
    ex_date: str  # yyyy-mm-dd, as the adapter dates the event (IST)
    source_ratio: float  # what Yahoo records
    true_ratio: float  # new shares per old share, all actions on the date combined
    evidence: str


YAHOO_SPLIT_CORRECTIONS: tuple[SplitCorrection, ...] = (
    SplitCorrection(
        symbol="BAJFINANCE.NS", ex_date="2025-06-16", source_ratio=2.0, true_ratio=10.0,
        evidence="FV 2->1 split + 4:1 bonus on one ex-date; NSE bhavcopy close 9331.00 on "
                 "2025-06-13 vs Yahoo back-adjusted 933.10",
    ),
)


def apply_split_corrections(
    actions: pd.DataFrame, corrections: tuple[SplitCorrection, ...] = YAHOO_SPLIT_CORRECTIONS
) -> tuple[pd.DataFrame, list[dict], list[dict]]:
    """Return (actions with corrected split ratios, applied, stale).

    `applied` lists each correction made; `stale` lists corrections whose event
    is present but no longer carries the recorded wrong ratio (left unchanged).
    """
    if actions is None or actions.empty or not corrections:
        return actions, [], []
    out = actions.copy()
    applied, stale = [], []
    for c in corrections:
        hit = (out["symbol"] == c.symbol) & (out["ex_date"] == c.ex_date) & (out["type"] == "split")
        if not hit.any():
            continue
        current = out.loc[hit, "ratio"].astype(float)
        wrong = (current - c.source_ratio).abs() <= 1e-9
        for ratio in current[~wrong]:
            stale.append({"symbol": c.symbol, "ex_date": c.ex_date, "expected_source_ratio": c.source_ratio,
                          "reported_ratio": float(ratio)})
        if wrong.any():
            out.loc[current[wrong].index, "ratio"] = c.true_ratio
            applied.append({"symbol": c.symbol, "ex_date": c.ex_date, "source_ratio": c.source_ratio,
                            "ratio": c.true_ratio})
    return out, applied, stale
