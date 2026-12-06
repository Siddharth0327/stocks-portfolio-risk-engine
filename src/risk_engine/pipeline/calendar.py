"""Trading calendar: weekdays minus a user-maintained holiday list, plus
user-confirmed overrides (market-wide gaps accepted as holidays).

Honest limitation: NSE holidays are NOT built in. Without a holiday file the
calendar is weekday-only and `market_closed_candidate` catches market-wide gaps.
`config/calendar.json` may declare `covered_until`; a run targeting a later date
fails with `calendar_gap` instead of guessing.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from ..domain.errors import RunFailed


class TradingCalendar:
    def __init__(self, holidays: set[str] | None = None, overrides: dict[str, bool] | None = None,
                 covered_until: str | None = None):
        self.holidays = set(holidays or ())
        self.overrides = dict(overrides or {})
        self.covered_until = covered_until

    def is_session(self, d: str) -> bool:
        if d in self.overrides:
            return self.overrides[d]
        return date.fromisoformat(d).weekday() < 5 and d not in self.holidays

    def sessions(self, start: str, end: str) -> list[str]:
        d, last = date.fromisoformat(start), date.fromisoformat(end)
        out = []
        while d <= last:
            s = d.isoformat()
            if self.is_session(s):
                out.append(s)
            d += timedelta(days=1)
        return out

    def last_session_on_or_before(self, d: str) -> str:
        cur = date.fromisoformat(d)
        for _ in range(15):
            if self.is_session(cur.isoformat()):
                return cur.isoformat()
            cur -= timedelta(days=1)
        raise RunFailed("calendar_gap", f"no session found within 15 days before {d}")

    def previous_session(self, d: str) -> str:
        return self.last_session_on_or_before((date.fromisoformat(d) - timedelta(days=1)).isoformat())

    def next_session(self, d: str) -> str:
        cur = date.fromisoformat(d) + timedelta(days=1)
        for _ in range(15):
            if self.is_session(cur.isoformat()):
                return cur.isoformat()
            cur += timedelta(days=1)
        raise RunFailed("calendar_gap", f"no session found within 15 days after {d}")

    def shift_sessions(self, d: str, n: int) -> str:
        """The session n sessions before d (n >= 0)."""
        cur = d
        for _ in range(n):
            cur = self.previous_session(cur)
        return cur

    def assert_covers(self, d: str) -> None:
        if self.covered_until and d > self.covered_until:
            raise RunFailed("calendar_gap", f"calendar covers through {self.covered_until}, target {d}")


def load_calendar(config_dir: Path, overrides: dict[str, bool]) -> TradingCalendar:
    path = config_dir / "calendar.json"
    holidays: set[str] = set()
    covered = None
    if path.exists():
        body = json.loads(path.read_text())
        holidays = set(body.get("holidays", []))
        covered = body.get("covered_until")
    return TradingCalendar(holidays, overrides, covered)
