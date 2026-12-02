from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

import pandas as pd

from risk_engine.storage.raw import RawArtifact

PRICE_COLUMNS = ["symbol", "trade_date", "source", "close_source", "close_adj", "volume", "fetch_id"]
ACTION_COLUMNS = ["symbol", "ex_date", "type", "source", "ratio", "cash_amount"]


class Capability(str, Enum):
    HISTORY = "history"
    ADJUSTED = "adjusted"
    ACTIONS = "actions"
    EOD_CLOSE = "eod_close"


@dataclass(frozen=True)
class FetchRequest:
    symbols: tuple[str, ...]
    start: str          # inclusive ISO date
    end: str            # inclusive ISO date
    fetch_date: str     # ISO date of the fetch (partitions raw storage)


@dataclass
class ParsedData:
    prices: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=PRICE_COLUMNS))
    actions: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=ACTION_COLUMNS))


class SourceAdapter(Protocol):
    name: str
    capabilities: frozenset[Capability]

    def fetch(self, request: FetchRequest) -> list[RawArtifact]: ...
    def parse(self, artifact: RawArtifact) -> ParsedData: ...  # pure: reads saved files only
