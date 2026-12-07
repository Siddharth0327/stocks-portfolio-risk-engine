"""Deterministic synthetic market for tests, CI, benchmarks and the UI demo.

NOT market data. It mimics the shapes the real adapters see, including the
awkward parts: Yahoo-style retroactive split/dividend adjustment, as-traded NSE
closes, holidays, and injectable faults. Because it is deterministic, the same
inputs always give the same prices, so pipeline reruns can be compared exactly.
"""
from __future__ import annotations

import zlib
from collections.abc import Sequence
from datetime import date

import numpy as np
import pandas as pd

from ..domain.errors import SourceError
from .yahoo import FIELDS, YahooAdapter


def _crc(s: str) -> int:
    return zlib.crc32(s.encode())


class SyntheticWorld:
    def __init__(self, symbols: Sequence[str], start: str = "2014-01-01", today: str = "2026-12-04",
                 seed: int = 7, splits: dict[str, list[tuple[str, float]]] | None = None,
                 dividends: dict[str, list[tuple[str, float]]] | None = None,
                 holidays: Sequence[str] = ()):
        self.symbols = list(symbols)
        self.today = today
        self.seed = seed
        self.splits = splits or {}
        self.dividends = dividends or {}
        self.holidays = set(holidays)
        self.shocks: dict[str, list[tuple[str, float]]] = {}  # permanent price-level jumps (set before first use)
        days = pd.bdate_range(start, "2030-12-31")
        self.all_sessions = [d.strftime("%Y-%m-%d") for d in days if d.strftime("%Y-%m-%d") not in self.holidays]
        self._cache: dict[str, pd.Series] = {}
        # fault injection
        self.fail_next: list[SourceError] = []  # raised one per downloader call
        self.omit: set[tuple[str, str]] = set()  # (canonical symbol, date) rows the source drops
        self.override_close: dict[tuple[str, str], float] = {}  # as-traded close overrides
        self.calls = 0

    # ---- calendar -------------------------------------------------------
    def sessions(self, start: str | None = None, end: str | None = None) -> list[str]:
        end = end or self.today
        return [s for s in self.all_sessions if (start is None or s >= start) and s <= end]

    # ---- price model ----------------------------------------------------
    def as_traded(self, sym: str) -> pd.Series:
        if sym not in self._cache:
            rng = np.random.default_rng(_crc(sym) ^ self.seed)
            n = len(self.all_sessions)
            s0 = 50 + (_crc(sym) % 900)
            ret = rng.normal(0.0003, 0.015, n)
            if _crc(sym) % 11 == 0:  # a few heavy-tailed names
                ret = ret + rng.standard_t(3, n) * 0.004
            path = pd.Series(s0 * np.exp(np.cumsum(ret)), index=self.all_sessions)
            for ex, ratio in self.splits.get(sym, []):
                path[path.index >= ex] = path[path.index >= ex] / ratio
            for day, factor in self.shocks.get(sym, []):
                path[path.index >= day] = path[path.index >= day] * factor
            self._cache[sym] = path
        return self._cache[sym]

    def _visible(self, events: list[tuple[str, float]]) -> list[tuple[str, float]]:
        return [(d, v) for d, v in events if d <= self.today]

    def close(self, sym: str) -> pd.Series:
        """Yahoo-style Close: back-adjusted for splits that are visible today."""
        a = self.as_traded(sym)
        factor = pd.Series(1.0, index=a.index)
        for ex, ratio in self._visible(self.splits.get(sym, [])):
            factor[factor.index < ex] *= ratio
        return a / factor

    def adj_close(self, sym: str) -> pd.Series:
        c = self.close(sym)
        factor = pd.Series(1.0, index=c.index)
        for ex, amount in self._visible(self.dividends.get(sym, [])):
            prev = c[c.index < ex]
            if len(prev):
                factor[factor.index < ex] *= 1 - amount / float(prev.iloc[-1])
        return c * factor

    def volume(self, sym: str) -> pd.Series:
        rng = np.random.default_rng(_crc(sym) + 99)
        v = rng.integers(50_000, 5_000_000, len(self.all_sessions)).astype(float)
        return pd.Series(v, index=self.all_sessions)

    # ---- Yahoo-shaped downloader ---------------------------------------
    def downloader(self, symbols: Sequence[str], start: str, end_excl: str) -> pd.DataFrame:
        self.calls += 1
        if self.fail_next:
            raise self.fail_next.pop(0)
        frames = {}
        idx = [s for s in self.sessions(start) if s < end_excl]
        for ysym in symbols:
            sym = ysym[:-3] if ysym.endswith(".NS") else ysym
            if sym not in self.symbols or not idx:
                continue
            c, adj, vol = self.close(sym), self.adj_close(sym), self.volume(sym)
            df = pd.DataFrame(index=pd.DatetimeIndex(idx))
            df["Open"] = c.loc[idx].to_numpy()
            df["High"] = c.loc[idx].to_numpy()
            df["Low"] = c.loc[idx].to_numpy()
            df["Close"] = c.loc[idx].to_numpy()
            df["Adj Close"] = adj.loc[idx].to_numpy()
            df["Volume"] = vol.loc[idx].to_numpy()
            div = pd.Series(0.0, index=idx)
            for ex, amount in self._visible(self.dividends.get(sym, [])):
                if ex in div.index:
                    div[ex] = amount
            spl = pd.Series(0.0, index=idx)
            for ex, ratio in self._visible(self.splits.get(sym, [])):
                if ex in spl.index:
                    spl[ex] = ratio
            df["Dividends"] = div.to_numpy()
            df["Stock Splits"] = spl.to_numpy()
            keep = [i for i, d in enumerate(idx) if (sym, d) not in self.omit]
            frames[ysym] = df.iloc[keep]
        if not frames:
            return pd.DataFrame()
        return _wide(frames)

    def yahoo_adapter(self, store) -> YahooAdapter:
        return YahooAdapter(store, downloader=self.downloader)

    # ---- bhavcopy -------------------------------------------------------
    def isin(self, sym: str) -> str:
        return f"INE{_crc(sym) % 10**9:09d}"

    def bhavcopy_csv(self, trade_date: str, layout: str = "legacy",
                     symbols: Sequence[str] | None = None) -> bytes:
        rows = []
        for sym in symbols or self.symbols:
            a = self.as_traded(sym)
            if trade_date not in a.index or (sym, trade_date) in self.omit:
                continue
            close = self.override_close.get((sym, trade_date), round(float(a[trade_date]), 2))
            vol = int(self.volume(sym)[trade_date])
            rows.append((sym, close, vol))
        d = date.fromisoformat(trade_date)
        if layout == "legacy":
            ts = d.strftime("%d-%b-%Y").upper()
            lines = ["SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,"]
            lines += [f"{s},EQ,{c},{c},{c},{c},{c},{c},{v},{c * v:.2f},{ts},100,{self.isin(s)}," for s, c, v in rows]
        else:
            lines = ["TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,TtlTradgVol"]
            lines += [f"{trade_date},{trade_date},CM,NSE,STK,1,{self.isin(s)},{s},EQ,{c},{c},{c},{c},{c},{c},{v}"
                      for s, c, v in rows]
        return ("\n".join(lines) + "\n").encode()


def _wide(frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Build yfinance's (field, ticker) MultiIndex layout."""
    parts = {}
    for sym, df in frames.items():
        for f in FIELDS:
            parts[(f, sym)] = df[f]
    out = pd.DataFrame(parts)
    out.columns = pd.MultiIndex.from_tuples(out.columns, names=["Price", "Ticker"])
    return out
