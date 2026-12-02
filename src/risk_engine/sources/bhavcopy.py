"""NSE CM bhavcopy, imported manually from the inbox (automated download is NOT enabled:
NSE's terms for automated access are unconfirmed).

ASSUMPTION - UNVERIFIED: column names follow the UDiFF layout as recalled
(TradDt, TckrSymb, ISIN, SctySrs, ClsPric, TtlTradgVol). Check against a real file in the
data trial; a mismatch raises SchemaChanged rather than guessing.
"""
import io
import uuid
from pathlib import Path

import pandas as pd

from risk_engine.domain.errors import PermanentSource, SchemaChanged
from risk_engine.storage.paths import DataPaths
from risk_engine.storage.raw import RawArtifact, save_raw

from .base import PRICE_COLUMNS, Capability, FetchRequest, ParsedData

REQUIRED = ["TradDt", "TckrSymb", "ISIN", "SctySrs", "ClsPric", "TtlTradgVol"]
MAX_BYTES = 50 * 1024 * 1024
EQUITY_SERIES = {"EQ"}


class BhavcopyAdapter:
    name = "bhavcopy"
    capabilities = frozenset({Capability.EOD_CLOSE})

    def __init__(self, paths: DataPaths):
        self.paths = paths

    def import_file(self, file: Path, expected_date: str, fetch_date: str) -> RawArtifact:
        """Validate size, schema and trade date, then store as an immutable raw artifact."""
        size = file.stat().st_size
        if size == 0 or size > MAX_BYTES:
            raise PermanentSource(f"bhavcopy file size {size} outside accepted range")
        data = file.read_bytes()
        df = self._read(data)
        dates = set(df["TradDt"].astype(str))
        if dates != {expected_date}:
            raise PermanentSource(f"bhavcopy trade dates {sorted(dates)} != expected {expected_date}")
        return save_raw(self.paths, self.name, fetch_date, uuid.uuid4().hex, data,
                        {"trade_date": expected_date, "original_name": file.name,
                         "format": "csv", "rows": len(df)})

    def fetch(self, request: FetchRequest) -> list[RawArtifact]:
        """Reads files placed in the inbox as bhavcopy_<YYYY-MM-DD>.csv for the requested range."""
        out = []
        for day in pd.date_range(request.start, request.end).strftime("%Y-%m-%d"):
            f = self.paths.inbox / f"bhavcopy_{day}.csv"
            if f.exists():
                out.append(self.import_file(f, day, request.fetch_date))
        return out

    @staticmethod
    def _read(data: bytes) -> pd.DataFrame:
        try:
            df = pd.read_csv(io.BytesIO(data), dtype=str)
        except Exception as e:
            raise SchemaChanged(f"bhavcopy unreadable: {e}") from e
        df.columns = [c.strip() for c in df.columns]
        missing = [c for c in REQUIRED if c not in df.columns]
        if missing:
            raise SchemaChanged(f"bhavcopy missing columns {missing}")
        return df

    def parse(self, artifact: RawArtifact) -> ParsedData:
        artifact.verify()
        df = self._read(artifact.payload.read_bytes())
        df = df[df["SctySrs"].str.strip().isin(EQUITY_SERIES)]
        prices = pd.DataFrame({
            "symbol": df["TckrSymb"].str.strip(), "trade_date": df["TradDt"].astype(str),
            "source": self.name,
            "close_source": pd.to_numeric(df["ClsPric"], errors="raise"),
            "close_adj": float("nan"),
            "volume": pd.to_numeric(df["TtlTradgVol"], errors="raise"),
            "fetch_id": artifact.fetch_id})[PRICE_COLUMNS].reset_index(drop=True)
        return ParsedData(prices=prices)
