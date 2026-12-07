"""Replay saved Yahoo v8 chart responses through the real yfinance library.

The fixtures under tests/fixtures/real/yahoo are real chart-API responses
(the endpoint yfinance itself calls). Patching yfinance's HTTP layer lets the
real `yf.download(..., auto_adjust=False, actions=True)` code path parse them,
so the test exercises yfinance's own column names and split handling rather
than a hand-written imitation. No network is used.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "real" / "yahoo"


def load_chart(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


class _Resp:
    def __init__(self, payload: dict):
        self._payload = payload
        self.text = json.dumps(payload)
        self.status_code = 200

    def json(self):
        return self._payload


def install(monkeypatch, tmp_path, charts: dict[str, dict]) -> None:
    """Route yfinance chart requests for each symbol to its saved response."""
    import yfinance as yf
    from yfinance import data as yfdata

    yf.set_tz_cache_location(str(tmp_path / "yf-tz"))

    def fake_get(self, url, params=None, timeout=30):
        m = re.search(r"/v8/finance/chart/([^/?]+)", url)
        if not m or m.group(1) not in charts:
            raise AssertionError(f"unexpected yfinance request in replay: {url}")
        return _Resp(charts[m.group(1)])

    monkeypatch.setattr(yfdata.YfData, "get", fake_get)
    monkeypatch.setattr(yfdata.YfData, "cache_get", fake_get)
