"""NSE bhavcopy reference source: manual import first.

Automated download is NOT enabled: permission has not been confirmed. Files are
downloaded by the user and imported through the service layer, which validates
size, schema, date and checksum before the bytes enter the raw store.

Two layouts are understood. Both are written from the publicly known NSE column
names and MUST be checked against real files during the data trial:
  legacy : SYMBOL, SERIES, CLOSE, TOTTRDQTY, TIMESTAMP (dd-MON-yyyy), optional ISIN
  udiff  : TckrSymb, SctySrs, ClsPric, TtlTradgVol, TradDt (yyyy-mm-dd), optional ISIN
The bhavcopy close is the as-traded close and is NOT adjusted for splits/bonuses.
"""
from __future__ import annotations

import io
import zipfile

import pandas as pd

from ..domain.errors import PermanentSource, SchemaChanged
from ..domain.types import Capability, FetchRequest, ParsedData, RawArtifact

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_UNZIPPED_BYTES = 200 * 1024 * 1024
ADAPTER_VERSION = 1
SERIES_OK = ("EQ", "BE")

LEGACY = {"symbol": "SYMBOL", "series": "SERIES", "close": "CLOSE", "volume": "TOTTRDQTY",
          "date": "TIMESTAMP", "isin": "ISIN"}
UDIFF = {"symbol": "TckrSymb", "series": "SctySrs", "close": "ClsPric", "volume": "TtlTradgVol",
         "date": "TradDt", "isin": "ISIN"}


def bhavcopy_symbol(canonical: str) -> str:
    return canonical


def _csv_bytes(payload: bytes) -> bytes:
    if len(payload) > MAX_FILE_BYTES:
        raise SchemaChanged(f"file larger than {MAX_FILE_BYTES // 2**20} MB")
    if payload[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as z:
                infos = [i for i in z.infolist() if not i.is_dir()]
                if len(infos) != 1 or not infos[0].filename.lower().endswith(".csv"):
                    raise SchemaChanged("zip must contain exactly one .csv file")
                if infos[0].file_size > MAX_UNZIPPED_BYTES:
                    raise SchemaChanged("zip member too large when expanded")
                with z.open(infos[0]) as f:
                    data = f.read(MAX_UNZIPPED_BYTES + 1)
                if len(data) > MAX_UNZIPPED_BYTES:
                    raise SchemaChanged("zip member too large when expanded")
                return data
        except zipfile.BadZipFile as err:
            raise SchemaChanged(f"bad zip file: {err}") from err
    return payload


def parse_bytes(payload: bytes) -> ParsedData:
    raw = _csv_bytes(payload)
    try:
        df = pd.read_csv(io.BytesIO(raw), dtype=str, skipinitialspace=True)
    except Exception as err:  # noqa: BLE001
        raise SchemaChanged(f"not a readable CSV: {err}") from err
    df.columns = [str(c).strip() for c in df.columns]
    cols = set(df.columns)
    layout = None
    for name, m in (("legacy", LEGACY), ("udiff", UDIFF)):
        if {m["symbol"], m["series"], m["close"], m["volume"], m["date"]} <= cols:
            layout = (name, m)
            break
    if layout is None:
        raise SchemaChanged(f"unrecognised bhavcopy columns: {sorted(cols)[:12]}")
    name, m = layout
    df = df[df[m["series"]].str.strip().isin(SERIES_OK)].copy()
    if df.empty:
        raise SchemaChanged("no EQ/BE rows")
    try:
        if name == "legacy":
            dates = pd.to_datetime(df[m["date"]].str.strip(), format="%d-%b-%Y").dt.strftime("%Y-%m-%d")
        else:
            dates = pd.to_datetime(df[m["date"]].str.strip(), format="%Y-%m-%d").dt.strftime("%Y-%m-%d")
        close = pd.to_numeric(df[m["close"]], errors="raise")
        volume = pd.to_numeric(df[m["volume"]], errors="raise")
    except (ValueError, TypeError) as err:
        raise SchemaChanged(f"bad date or number: {err}") from err
    if dates.nunique() != 1:
        raise SchemaChanged(f"file must hold exactly one trade date, found {sorted(dates.unique())[:5]}")
    df["_series"] = df[m["series"]].str.strip()
    out = pd.DataFrame({"symbol": df[m["symbol"]].str.strip(), "trade_date": dates,
                        "close_source": close, "close_adj": float("nan"), "volume": volume,
                        "_series": df["_series"]})
    out = out.sort_values(["symbol", "_series"]).drop_duplicates("symbol", keep="first").drop(columns="_series")
    isin: dict[str, str] = {}
    if m["isin"] in df.columns:
        for sym, i in zip(df[m["symbol"]].str.strip(), df[m["isin"]].fillna("").str.strip(), strict=True):
            if i:
                isin.setdefault(sym, i)
    actions = pd.DataFrame(columns=["symbol", "ex_date", "type", "ratio", "cash_amount"])
    return ParsedData(prices=out.reset_index(drop=True), actions=actions, isin=isin,
                      flags={"trade_date": str(dates.iloc[0]), "layout": name, "rows": len(out)})


class BhavcopyAdapter:
    name = "nse_bhavcopy"
    capabilities = frozenset({Capability.EOD_CLOSE})

    def fetch(self, request: FetchRequest) -> list[RawArtifact]:
        raise PermanentSource("automated bhavcopy download is not enabled; import the file manually")

    def parse(self, artifact: RawArtifact) -> ParsedData:
        return parse_bytes(artifact.payload)
