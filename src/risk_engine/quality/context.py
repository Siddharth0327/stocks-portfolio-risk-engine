from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pandas as pd

from ..domain.settings import Settings

if TYPE_CHECKING:  # the pipeline imports quality; importing it back at runtime would be a cycle
    from ..pipeline.calendar import TradingCalendar


@dataclass
class CheckContext:
    settings: Settings
    as_of: str
    calendar: TradingCalendar
    held: set[int]
    tracked: set[int]
    primary: pd.DataFrame  # new primary rows: instrument_id, trade_date, close_source, close_adj, volume, fetch_id
    reference: pd.DataFrame  # new reference rows (same columns)
    baseline_primary: pd.DataFrame  # accepted primary rows in the overlap window
    baseline_reference: pd.DataFrame
    actions: pd.DataFrame  # new corporate actions: instrument_id, ex_date, type, ratio, cash_amount
    baseline_actions: pd.DataFrame
    baseline_last: dict[int, str]  # last accepted primary date per instrument
    full_history: set[int]  # instruments whose complete history was re-fetched this run
    duplicate_keys: list[tuple[int, str]] = field(default_factory=list)
    instrument_isin: dict[int, str | None] = field(default_factory=dict)
    reference_isin: dict[int, str] = field(default_factory=dict)
    actions_present: bool = True
    auto_non_sessions: list[str] = field(default_factory=list)  # filled by the market-gap rule
