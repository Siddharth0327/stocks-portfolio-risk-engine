"""Findings, persisted decisions and what they mean for each portfolio.

Status per finding:
  info / warn   never gate anything
  blocked       BLOCK severity; cannot be accepted by anyone
  unresolved    HOLD without a decision: the affected portfolio waits for review
  accepted      HOLD with an 'accept' decision: the value may enter the baseline
  rejected      HOLD with a 'reject' decision: the value is withheld
Decisions are keyed by fingerprint, so they persist until the observed values or the
rule version change.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..domain.types import Finding, Severity


@dataclass(frozen=True)
class Resolved:
    finding: Finding
    status: str
    decision: dict | None = None

    @property
    def fingerprint(self) -> str:
        return self.finding.fingerprint


def finding_to_dict(f: Finding) -> dict:
    return {"rule_id": f.rule_id, "rule_version": f.rule_version, "severity": f.severity.name,
            "instrument_id": f.instrument_id, "trade_date": f.trade_date, "detail": f.detail,
            "fingerprint": f.fingerprint}


def finding_from_dict(d: dict) -> Finding:
    return Finding(d["rule_id"], int(d["rule_version"]), Severity[d["severity"]], d.get("instrument_id"),
                   d.get("trade_date"), d.get("detail", {}))


def resolve(findings: list[Finding], decisions: dict[str, dict]) -> list[Resolved]:
    out = []
    for f in findings:
        if f.severity == Severity.BLOCK:
            out.append(Resolved(f, "blocked"))
        elif f.severity == Severity.HOLD:
            d = decisions.get(f.fingerprint)
            if d is None:
                out.append(Resolved(f, "unresolved"))
            else:
                out.append(Resolved(f, "accepted" if d["decision"] == "accept" else "rejected", d))
        elif f.severity == Severity.WARN:
            out.append(Resolved(f, "warn"))
        else:
            out.append(Resolved(f, "info"))
    return out


def affects(f: Finding, held: set[int]) -> bool:
    """Instrument-scoped findings affect portfolios holding it; run-wide ones affect all."""
    return f.instrument_id is None or f.instrument_id in held


def gate(resolved: list[Resolved], held: set[int]) -> tuple[str, list[dict]]:
    """Portfolio gate from findings alone: 'blocked' | 'awaiting_review' | 'passed' + reasons."""
    relevant = [r for r in resolved if affects(r.finding, held)]
    blocked = [r for r in relevant if r.status == "blocked"]
    unresolved = [r for r in relevant if r.status == "unresolved"]
    if blocked:
        return "blocked", [_reason(r) for r in blocked]
    if unresolved:
        return "awaiting_review", [_reason(r) for r in unresolved]
    return "passed", []


def _reason(r: Resolved) -> dict:
    f = r.finding
    return {"rule": f.rule_id, "instrument_id": f.instrument_id, "trade_date": f.trade_date,
            "fingerprint": f.fingerprint, "status": r.status}
