import pytest

from risk_engine.domain.errors import PermanentSource, SchemaChanged
from risk_engine.sources.base import FetchRequest
from risk_engine.sources.bhavcopy import BhavcopyAdapter
from risk_engine.storage.paths import DataPaths


@pytest.fixture
def ad(tmp_path):
    return BhavcopyAdapter(DataPaths(tmp_path).ensure())


def test_import_and_parse_keeps_equity_series_only(ad, fixtures):
    art = ad.import_file(fixtures / "bhavcopy_2026-11-18.csv", "2026-11-18", "2026-11-19")
    p = ad.parse(art).prices
    assert sorted(p["symbol"]) == ["ABC", "XYZ"]  # GB series dropped
    assert p["close_adj"].isna().all() and (p["source"] == "bhavcopy").all()
    assert p.set_index("symbol").loc["ABC", "close_source"] == 101.0


def test_wrong_trade_date_rejected(ad, fixtures):
    with pytest.raises(PermanentSource):
        ad.import_file(fixtures / "bhavcopy_2026-11-18.csv", "2026-11-19", "2026-11-19")


def test_schema_change_and_empty_rejected(ad, tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("a,b\n1,2\n")
    with pytest.raises(SchemaChanged):
        ad.import_file(f, "2026-11-18", "d")
    f.write_text("")
    with pytest.raises(PermanentSource):
        ad.import_file(f, "2026-11-18", "d")


def test_fetch_reads_inbox_by_date(ad, fixtures):
    (ad.paths.inbox / "bhavcopy_2026-11-20.csv").write_bytes((fixtures / "bhavcopy_2026-11-20.csv").read_bytes())
    arts = ad.fetch(FetchRequest((), "2026-11-18", "2026-11-20", "2026-11-21"))
    assert len(arts) == 1 and arts[0].meta()["trade_date"] == "2026-11-20"
