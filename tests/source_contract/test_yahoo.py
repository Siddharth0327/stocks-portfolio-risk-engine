import pandas as pd
import pytest

from risk_engine.domain.errors import NotYetAvailable, RateLimited, SchemaChanged, Transient
from risk_engine.sources.base import FetchRequest
from risk_engine.sources.yahoo import YahooAdapter
from risk_engine.storage.paths import DataPaths

REQ = FetchRequest(("ABC",), "2026-11-16", "2026-11-20", "2026-11-21")


@pytest.fixture
def paths(tmp_path):
    return DataPaths(tmp_path).ensure()


def test_fetch_saves_immutable_raw_then_parse_works_offline(paths, csv_downloader):
    ad = YahooAdapter(paths, csv_downloader)
    [art] = ad.fetch(REQ)
    assert art.meta()["symbol"] == "ABC" and art.meta()["rows"] == 5
    ad2 = YahooAdapter(paths, downloader=lambda *a: (_ for _ in ()).throw(AssertionError("network!")))
    data = ad2.parse(art)  # no downloader use
    assert list(data.prices["trade_date"]) == ["2026-11-16", "2026-11-17", "2026-11-18",
                                               "2026-11-19", "2026-11-20"]
    assert data.prices["close_adj"].iloc[0] == 49.5
    splits = data.actions[data.actions["type"] == "split"]
    assert list(zip(splits["ex_date"], splits["ratio"])) == [("2026-11-19", 2.0)]
    div = data.actions[data.actions["type"] == "dividend"]
    assert list(zip(div["ex_date"], div["cash_amount"])) == [("2026-11-20", 0.5)]


def test_corrupted_raw_is_detected(paths, csv_downloader):
    [art] = YahooAdapter(paths, csv_downloader).fetch(REQ)
    art.payload.write_bytes(b"tampered")
    with pytest.raises(SchemaChanged):
        YahooAdapter(paths, csv_downloader).parse(art)


def test_schema_change_rejected(paths):
    bad = lambda s, a, b: pd.DataFrame({"Close": [1.0]}, index=pd.to_datetime(["2026-11-16"]))
    [art] = YahooAdapter(paths, bad).fetch(REQ)
    with pytest.raises(SchemaChanged):
        YahooAdapter(paths, bad).parse(art)


def test_empty_is_not_yet_available(paths, csv_downloader):
    with pytest.raises(NotYetAvailable):
        YahooAdapter(paths, csv_downloader).fetch(FetchRequest(("NOPE",), "2026-11-16", "2026-11-20", "d"))


def test_library_errors_are_typed(paths):
    class YFRateLimitError(Exception): ...
    def limited(*a): raise YFRateLimitError("slow down")
    def broken(*a): raise ConnectionError("down")
    with pytest.raises(RateLimited):
        YahooAdapter(paths, limited).fetch(REQ)
    with pytest.raises(Transient):
        YahooAdapter(paths, broken).fetch(REQ)
