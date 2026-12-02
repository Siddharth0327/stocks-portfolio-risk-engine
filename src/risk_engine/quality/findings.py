import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Protocol

import pandas as pd

from risk_engine.domain.types import Severity
from risk_engine.services import audit


@dataclass(frozen=True)
class Finding:
    rule_id: str
    rule_version: int
    severity: Severity
    symbol: str
    trade_date: str
    observed: dict = field(default_factory=dict)
    message: str = ""

    @property
    def fingerprint(self) -> str:
        """Same rule version, instrument, date and observed values -> same fingerprint."""
        body = json.dumps([self.rule_id, self.rule_version, self.symbol, self.trade_date,
                           self.observed], sort_keys=True, default=str)
        return hashlib.sha256(body.encode()).hexdigest()[:20]


@dataclass
class CheckContext:
    prices: pd.DataFrame            # primary source rows (PRICE_COLUMNS)
    actions: pd.DataFrame           # corporate actions (ACTION_COLUMNS)
    reference: pd.DataFrame | None  # reference source rows, or None if unavailable
    held_symbols: frozenset[str]
    expected_dates: tuple[str, ...]  # exchange sessions that should have data
    settings: dict


class Rule(Protocol):
    rule_id: str
    version: int

    def evaluate(self, ctx: CheckContext) -> list[Finding]: ...


def record_decision(conn: sqlite3.Connection, finding: Finding, decision: str,
                    reason: str, actor: str) -> None:
    """Persist an accept/reject. Blocked findings can never be accepted; a reason is required."""
    if decision not in ("accept", "reject"):
        raise ValueError(decision)
    if not reason.strip():
        raise ValueError("a reason is required")
    if finding.severity is Severity.BLOCK and decision == "accept":
        raise PermissionError("blocked findings cannot be accepted")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("INSERT INTO finding_decisions(fingerprint,decision,reason,actor,decided_at) "
                     "VALUES (?,?,?,?,?)",
                     (finding.fingerprint, decision, reason, actor, audit.utcnow()))
        audit.record(conn, actor, f"finding.{decision}", finding.fingerprint, reason=reason)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def unresolved(conn: sqlite3.Connection, findings: list[Finding]) -> list[Finding]:
    """Findings that still need attention: warnings never do; holds need an 'accept';
    blocks are never resolved. The latest decision per fingerprint wins."""
    latest = {r["fingerprint"]: r["decision"] for r in conn.execute(
        "SELECT fingerprint, decision FROM finding_decisions ORDER BY decision_id")}
    out = []
    for f in findings:
        if f.severity is Severity.WARN:
            continue
        if f.severity is Severity.HOLD and latest.get(f.fingerprint) == "accept":
            continue
        out.append(f)
    return out
