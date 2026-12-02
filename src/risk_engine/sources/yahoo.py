"""Yahoo Finance via yfinance, one symbol per raw artifact.

Expected downloader output (what yfinance returns for one ticker with auto_adjust=False,
actions=True): a DataFrame indexed by date with Close, Adj Close, Volume, Dividends,
Stock Splits. The raw payload is that table serialized to parquet - NOT the original wire
bytes (a yfinance limitation). Whether Yahoo's Close is split-adjusted for old dates must be
established in the data trial; this adapter records the values exactly as received.
"""
import io
import uuid
from typing import Callable

import pandas as pd

from risk_engine.domain.errors import (NotYetAvailable, PermanentSource, RateLimited,
                                       SchemaChanged, SourceError, Transient)
from risk_engine.storage.paths import DataPaths
from risk_engine.storage.raw import RawArtifact, save_raw

from .base import ACTION_COLUMNS, PRICE_COLUMNS, Capability, FetchRequest, ParsedData

REQUIRED = ["Close", "Adj Close", "Volume", "Dividends", "Stock Splits"]
Downloader = Callable[[str, str, str], pd.DataFrame]  # (symbol, start, end) -> table


def yfinance_downloader(symbol: str, start: str, end: str) -> pd.DataFrame:
    import yfinance as yf  # optional dependency
    end_exclusive = (pd.Timestamp(end) + pd.Timedelta(days=1)).date().isoformat()
    return yf.Ticker(symbol).history(start=start, end=end_exclusive, auto_adjust=False, actions=True)


class YahooAdapter:
    name = "yahoo"
    capabilities = frozenset({Capability.HISTORY, Capability.ADJUSTED, Capability.ACTIONS,
                              Capability.EOD_CLOSE})

    def __init__(self, paths: DataPaths, downloader: Downloader = yfinance_downloader):
        self.paths, self.downloader = paths, downloader

    def fetch(self, request: FetchRequest) -> list[RawArtifact]:
        out = []
        for symbol in request.symbols:
            try:
                df = self.downloader(symbol, request.start, request.end)
            except SourceError:
                raise
            except Exception as e:  # map library errors onto typed ones
                if "RateLimit" in type(e).__name__ or "Too Many Requests" in str(e):
                    raise RateLimited(str(e)) from e
                raise Transient(f"{type(e).__name__}: {e}") from e
            if df is None or len(df) == 0:
                raise NotYetAvailable(f"no rows for {symbol} {request.start}..{request.end}")
            buf = io.BytesIO()
            df.to_parquet(buf)
            out.append(save_raw(
                self.paths, self.name, request.fetch_date, uuid.uuid4().hex, buf.getvalue(),
                {"symbol": symbol, "start": request.start, "end": request.end,
                 "format": "yfinance-table-parquet", "rows": len(df)}))
        return out

    def parse(self, artifact: RawArtifact) -> ParsedData:
        artifact.verify()
        meta = artifact.meta()
        df = pd.read_parquet(artifact.payload)
        missing = [c for c in REQUIRED if c not in df.columns]
        if missing:
            raise SchemaChanged(f"yahoo table missing columns {missing}")
        idx = pd.DatetimeIndex(df.index)
        if idx.tz is not None:
            idx = idx.tz_localize(None)
        dates = idx.strftime("%Y-%m-%d")
        prices = pd.DataFrame({
            "symbol": meta["symbol"], "trade_date": dates, "source": self.name,
            "close_source": df["Close"].astype("float64").to_numpy(),
            "close_adj": df["Adj Close"].astype("float64").to_numpy(),
            "volume": df["Volume"].astype("float64").to_numpy(),
            "fetch_id": artifact.fetch_id})[PRICE_COLUMNS]
        rows = []
        for d, split, div in zip(dates, df["Stock Splits"], df["Dividends"]):
            if pd.notna(split) and split not in (0, 1):
                rows.append((meta["symbol"], d, "split", self.name, float(split), None))
            if pd.notna(div) and div > 0:
                rows.append((meta["symbol"], d, "dividend", self.name, None, float(div)))
        actions = pd.DataFrame(rows, columns=ACTION_COLUMNS)
        return ParsedData(prices=prices, actions=actions)
