"""Source contract tests: saved samples parse; schema changes are rejected."""
import io
import zipfile

import pandas as pd
import pytest

from risk_engine.domain import FetchRequest, NotYetAvailable, RateLimited, SchemaChanged, Transient
from risk_engine.domain.types import RawArtifact
from risk_engine.sources import BhavcopyAdapter, RetryPolicy, call_with_retries
from risk_engine.sources.bhavcopy import parse_bytes
from risk_engine.sources.synthetic import SyntheticWorld
from risk_engine.storage import DataDir, RawStore


@pytest.fixture()
def world():
    return SyntheticWorld(["AAA", "BBB"], start="2024-01-01", today="2025-06-30",
                          splits={"AAA": [("2025-03-03", 2.0)]},
                          dividends={"BBB": [("2025-02-10", 5.0)]})


@pytest.fixture()
def store(tmp_path):
    return RawStore(DataDir.open(tmp_path / "d", allow_in_repo=True))


def test_yahoo_roundtrip_saves_evidence_then_parses_offline(world, store):
    ad = world.yahoo_adapter(store)
    art = ad.fetch(FetchRequest("yahoo", ("AAA.NS", "BBB.NS"), "2025-01-01", "2025-06-30"))[0]
    assert art.meta["limitation"].startswith("payload is a serialized")
    reloaded = store.load(art.fetch_id)  # evidence exists on disk before parsing
    parsed = ad.parse(reloaded)
    assert {"AAA.NS", "BBB.NS"} == set(parsed.prices["symbol"])
    assert parsed.flags["actions_present"]
    kinds = parsed.actions.groupby(["symbol", "type"]).size().to_dict()
    assert kinds[("AAA.NS", "split")] == 1 and kinds[("BBB.NS", "dividend")] == 1
    assert parsed.actions.query("type=='split'")["ratio"].iloc[0] == 2.0


def test_yahoo_close_is_split_adjusted_and_asset_traded_differs(world):
    c = world.close("AAA")
    a = world.as_traded("AAA")
    assert c["2025-03-04"] == pytest.approx(a["2025-03-04"])
    assert c["2025-02-28"] == pytest.approx(a["2025-02-28"] / 2)  # history halved retroactively


def test_yahoo_empty_window_is_not_yet_available(world, store):
    with pytest.raises(NotYetAvailable):
        world.yahoo_adapter(store).fetch(FetchRequest("yahoo", ("AAA.NS",), "2026-01-01", "2026-01-05"))


def test_yahoo_schema_change_rejected(world, store):
    ad = world.yahoo_adapter(store)
    bad = pd.DataFrame({"symbol": ["A"], "trade_date": ["2025-01-02"], "price": [1.0]})
    buf = io.BytesIO()
    bad.to_parquet(buf)
    with pytest.raises(SchemaChanged):
        ad.parse(RawArtifact("yahoo", "x", buf.getvalue(), {}))
    with pytest.raises(SchemaChanged):
        ad.parse(RawArtifact("yahoo", "x", b"not parquet", {}))


@pytest.mark.parametrize("layout", ["legacy", "udiff"])
def test_bhavcopy_layouts_parse(world, layout):
    data = world.bhavcopy_csv("2025-04-02", layout)
    p = parse_bytes(data)
    assert p.flags["trade_date"] == "2025-04-02" and p.flags["layout"] == layout
    assert set(p.prices["symbol"]) == {"AAA", "BBB"}
    assert p.isin["AAA"] == world.isin("AAA")
    assert p.prices["close_adj"].isna().all()  # reference carries no adjusted close


def test_bhavcopy_zip_and_limits(world):
    data = world.bhavcopy_csv("2025-04-02")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("cm02APR2025bhav.csv", data)
    assert parse_bytes(buf.getvalue()).flags["rows"] == 2
    two = io.BytesIO()
    with zipfile.ZipFile(two, "w") as z:
        z.writestr("a.csv", data)
        z.writestr("b.csv", data)
    with pytest.raises(SchemaChanged):
        parse_bytes(two.getvalue())


def test_bhavcopy_rejects_unknown_schema_and_mixed_dates(world):
    with pytest.raises(SchemaChanged):
        parse_bytes(b"a,b,c\n1,2,3\n")
    d1 = world.bhavcopy_csv("2025-04-02").decode().splitlines()
    d2 = world.bhavcopy_csv("2025-04-03").decode().splitlines()
    mixed = "\n".join(d1 + d2[1:]).encode()
    with pytest.raises(SchemaChanged):
        parse_bytes(mixed)


def test_bhavcopy_has_no_automated_fetch():
    with pytest.raises(Exception, match="not enabled"):
        BhavcopyAdapter().fetch(FetchRequest("nse_bhavcopy", ("A",), "2025-01-01", "2025-01-02"))


def test_retry_policy_behaviour():
    sleeps = []
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise Transient("blip")
        return "ok"

    out = call_with_retries(flaky, RetryPolicy(retries=3, base_delay=1, jitter=0), sleep=sleeps.append)
    assert out == "ok" and sleeps == [1.0, 2.0]  # increasing delay

    def always():
        raise Transient("down")

    with pytest.raises(Transient):
        call_with_retries(always, RetryPolicy(retries=3, jitter=0), sleep=lambda s: None)

    def rate():
        raise RateLimited("slow down", retry_after=7)

    waits = []
    with pytest.raises(RateLimited):
        call_with_retries(rate, RetryPolicy(retries=2, jitter=0), sleep=waits.append)
    assert waits == [7, 7]  # honours the source's wait

    # a retry-after longer than the run limit is not waited for
    with pytest.raises(RateLimited):
        call_with_retries(lambda: (_ for _ in ()).throw(RateLimited("x", retry_after=999)),
                          RetryPolicy(retries=3, time_limit=10, jitter=0), sleep=waits.append)


def test_non_retryable_errors_raise_immediately():
    from risk_engine.domain import AuthRequired, PermanentSource

    for exc in (AuthRequired("login"), SchemaChanged("x"), PermanentSource("gone")):
        n = {"c": 0}

        def f(exc=exc, n=n):
            n["c"] += 1
            raise exc

        with pytest.raises(type(exc)):
            call_with_retries(f, RetryPolicy(), sleep=lambda s: None)
        assert n["c"] == 1
