"""Yahoo Finance (yfinance) primary source.

yfinance is unofficial: its rate limits, adjustment semantics and permitted use
must be verified in the phase-0 data trial (see docs/data-trial.md).

What this adapter does and does not promise:
* It requests UNADJUSTED fields plus corporate actions (auto_adjust=False,
  actions=True) so `Close` and `Adj Close` stay distinguishable.
* `Close` is stored as `close_source`, exactly as the source reported it. Yahoo
  back-adjusts `Close` for splits, so it is NOT assumed to be the as-traded
  close; the reconciliation step multiplies by known split ratios before it
  compares with NSE bhavcopy.
* Yahoo's split events can understate a combined split + bonus even though its
  `Close` carries the full adjustment (BAJFINANCE 2025-06-16). `parse` replaces
  such ratios from `action_corrections.YAHOO_SPLIT_CORRECTIONS` and reports
  each change in the parse flags.
* The saved payload is a serialized response table (Parquet), not the original
  wire bytes. That limitation is recorded in each artifact's meta.json.
"""
from __future__ import annotations

import io
from collections.abc import Callable, Sequence
from datetime import date, timedelta

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ..domain.errors import (
    NotYetAvailable,
    PermanentSource,
    RateLimited,
    SchemaChanged,
    SourceError,
    Transient,
)
from ..domain.types import Capability, FetchRequest, ParsedData, RawArtifact
from ..storage.raw import RawStore
from .action_corrections import CORRECTIONS_VERSION, apply_split_corrections

ADAPTER_VERSION = 1
FORMAT = "parquet-long-v1"
FIELDS = ["Open", "High", "Low", "Close", "Adj Close", "Volume", "Dividends", "Stock Splits"]
LONG_COLUMNS = ["symbol", "trade_date", "open", "high", "low", "close", "adj_close", "volume",
                "dividends", "splits"]
REQUIRED_PRICE_COLUMNS = {"symbol", "trade_date", "close", "adj_close", "volume"}

Downloader = Callable[[Sequence[str], str, str], pd.DataFrame]


def yahoo_symbol(canonical: str) -> str:
    return f"{canonical}.NS"


def _yf_download(symbols: Sequence[str], start: str, end_exclusive: str) -> pd.DataFrame:
    import yfinance as yf

    return yf.download(list(symbols), start=start, end=end_exclusive, auto_adjust=False, actions=True,
                       progress=False, group_by="column", threads=False)


def _classify(err: Exception) -> Exception:
    name = type(err).__name__
    if "RateLimit" in name or "429" in str(err):
        return RateLimited(str(err))
    if isinstance(err, (KeyError, AttributeError, TypeError, ValueError)):
        return SchemaChanged(f"unexpected response shape: {err!r}")
    return Transient(f"{name}: {err}")


def to_long(frame: pd.DataFrame, symbols: Sequence[str]) -> pd.DataFrame:
    """yfinance wide frame (fields x symbols) -> long table, dropping all-empty rows."""
    parts = []
    for sym in symbols:
        if isinstance(frame.columns, pd.MultiIndex):
            lvl = 1 if sym in frame.columns.get_level_values(1) else None
            if lvl is None:
                continue
            sub = frame.xs(sym, axis=1, level=1)
        else:
            sub = frame
        sub = sub.copy()
        for f in FIELDS:
            if f not in sub.columns:
                sub[f] = float("nan")
        sub = sub[FIELDS]
        sub = sub[sub[["Close", "Adj Close"]].notna().any(axis=1)]
        if sub.empty:
            continue
        out = pd.DataFrame({
            "symbol": sym,
            "trade_date": [pd.Timestamp(i).strftime("%Y-%m-%d") for i in sub.index],
            "open": sub["Open"].to_numpy(), "high": sub["High"].to_numpy(), "low": sub["Low"].to_numpy(),
            "close": sub["Close"].to_numpy(), "adj_close": sub["Adj Close"].to_numpy(),
            "volume": sub["Volume"].to_numpy(), "dividends": sub["Dividends"].to_numpy(),
            "splits": sub["Stock Splits"].to_numpy(),
        })
        parts.append(out)
    if not parts:
        return pd.DataFrame({c: pd.Series(dtype="object" if c in ("symbol", "trade_date") else "float64")
                             for c in LONG_COLUMNS})
    return pd.concat(parts, ignore_index=True)


class YahooAdapter:
    name = "yahoo"
    capabilities = frozenset({Capability.HISTORY, Capability.ADJUSTED, Capability.ACTIONS,
                              Capability.EOD_CLOSE})

    def __init__(self, store: RawStore | None = None, downloader: Downloader | None = None):
        self.store = store
        self._download = downloader or _yf_download

    def fetch(self, request: FetchRequest) -> list[RawArtifact]:
        if request.source != self.name:
            raise PermanentSource(f"request for {request.source} sent to {self.name}")
        if self.store is None:
            raise PermanentSource("adapter has no raw store; evidence must be saved before parsing")
        end_excl = (date.fromisoformat(request.end) + timedelta(days=1)).isoformat()
        try:
            frame = self._download(request.symbols, request.start, end_excl)
            long = to_long(frame, request.symbols)
        except SourceError:  # already typed (including AuthRequired): pass through untouched
            raise
        except Exception as err:  # noqa: BLE001 - classified into typed errors
            raise _classify(err) from err
        if long.empty:
            raise NotYetAvailable("source returned no rows for the requested window")
        buf = io.BytesIO()
        pq.write_table(pa.Table.from_pandas(long, preserve_index=False), buf, compression="zstd",
                       use_dictionary=False)
        try:
            import yfinance

            version = yfinance.__version__
        except Exception:  # noqa: BLE001
            version = "unknown"
        meta = {
            "adapter": self.name, "adapter_version": ADAPTER_VERSION, "format": FORMAT,
            "request": {"symbols": list(request.symbols), "start": request.start, "end": request.end,
                        "purpose": request.purpose},
            "auto_adjust": False, "actions": True, "library_version": version,
            "limitation": "payload is a serialized response table, not the original wire bytes",
            "symbols_returned": sorted(set(long["symbol"])),
        }
        return [self.store.save(self.name, buf.getvalue(), meta)]

    def parse(self, artifact: RawArtifact) -> ParsedData:
        """Pure: bytes -> typed tables. No network, no clock."""
        try:
            table = pq.read_table(io.BytesIO(artifact.payload))
        except Exception as err:  # noqa: BLE001
            raise SchemaChanged(f"cannot read payload: {err}") from err
        df = table.to_pandas()
        missing = REQUIRED_PRICE_COLUMNS - set(df.columns)
        if missing:
            raise SchemaChanged(f"missing columns {sorted(missing)}")
        try:
            prices = pd.DataFrame({
                "symbol": df["symbol"].astype(str), "trade_date": df["trade_date"].astype(str),
                "close_source": pd.to_numeric(df["close"], errors="raise"),
                "close_adj": pd.to_numeric(df["adj_close"], errors="raise"),
                "volume": pd.to_numeric(df["volume"], errors="raise"),
            })
        except (ValueError, TypeError) as err:
            raise SchemaChanged(f"non-numeric price column: {err}") from err
        actions_present = {"dividends", "splits"} <= set(df.columns)
        rows = []
        if actions_present:
            for r in df.itertuples(index=False):
                if pd.notna(r.dividends) and r.dividends > 0:
                    rows.append((r.symbol, r.trade_date, "dividend", float("nan"), float(r.dividends)))
                if pd.notna(r.splits) and r.splits > 0 and r.splits != 1:
                    rows.append((r.symbol, r.trade_date, "split", float(r.splits), float("nan")))
        actions = pd.DataFrame(rows, columns=["symbol", "ex_date", "type", "ratio", "cash_amount"])
        actions, applied, stale = apply_split_corrections(actions)
        flags = {"actions_present": actions_present, "corrections_version": CORRECTIONS_VERSION,
                 "action_corrections": applied, "stale_corrections": stale}
        return ParsedData(prices=prices, actions=actions, flags=flags)
