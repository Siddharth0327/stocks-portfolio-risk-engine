"""Plain domain types. No I/O, no imports from storage, sources or UI."""
from __future__ import annotations

import enum
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol


class Capability(enum.Enum):
    HISTORY = "history"
    ADJUSTED = "adjusted"
    ACTIONS = "actions"
    EOD_CLOSE = "eod_close"


class Severity(enum.IntEnum):
    INFO = 0
    WARN = 1
    HOLD = 2
    BLOCK = 3


class RunState:
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class OutcomeState:
    PASSED = "passed"
    AWAITING_REVIEW = "awaiting_review"
    BLOCKED = "blocked"
    PUBLISHED = "published"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


PRIMARY_SOURCE = "yahoo"
REFERENCE_SOURCE = "nse_bhavcopy"


@dataclass(frozen=True)
class FetchRequest:
    """What to fetch from one source. `symbols` are source-native symbols."""

    source: str
    symbols: tuple[str, ...]
    start: str  # ISO date, inclusive
    end: str  # ISO date, inclusive
    purpose: str = "incremental"  # incremental | full_history


@dataclass
class RawArtifact:
    """A saved source response. `payload` is bytes exactly as stored."""

    source: str
    fetch_id: str
    payload: bytes
    meta: dict[str, Any]


@dataclass
class ParsedData:
    """Typed tables parsed (purely) from one raw artifact."""

    prices: Any  # DataFrame: symbol, trade_date, close_source, close_adj, volume
    actions: Any  # DataFrame: symbol, ex_date, type, ratio, cash_amount
    isin: dict[str, str] = field(default_factory=dict)
    flags: dict[str, Any] = field(default_factory=dict)  # e.g. actions_present, trade_date


@dataclass(frozen=True)
class Finding:
    rule_id: str
    rule_version: int
    severity: Severity
    instrument_id: int | None
    trade_date: str | None
    detail: dict[str, Any]

    @property
    def fingerprint(self) -> str:
        """Same rule version, instrument, date and observed values => same id."""
        body = json.dumps(
            [self.rule_id, self.rule_version, self.instrument_id, self.trade_date, self.detail],
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(body.encode()).hexdigest()[:32]


@dataclass
class Holding:
    instrument_id: int
    symbol: str
    quantity: int


class SourceAdapter(Protocol):
    name: str
    capabilities: frozenset[Capability]

    def fetch(self, request: FetchRequest) -> list[RawArtifact]: ...

    def parse(self, artifact: RawArtifact) -> ParsedData: ...


def iso(d: date | str) -> str:
    return d if isinstance(d, str) else d.isoformat()
