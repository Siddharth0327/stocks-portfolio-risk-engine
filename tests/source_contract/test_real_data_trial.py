"""Phase-0 data trial on REAL Yahoo responses (and NSE bhavcopy files when present).

Fixtures: tests/fixtures/real/ (see docs/data-trial.md for how they were fetched).
Everything here runs offline: saved Yahoo chart responses are replayed through
the real yfinance library and the real YahooAdapter.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

pytest.importorskip("yfinance")

from risk_engine.domain import FetchRequest, NotYetAvailable  # noqa: E402
from risk_engine.domain.errors import PermanentSource  # noqa: E402
from risk_engine.quality.rules import as_traded_factor  # noqa: E402
from risk_engine.sources import YahooAdapter  # noqa: E402
from risk_engine.sources.bhavcopy import parse_bytes  # noqa: E402
from risk_engine.sources.yahoo import FIELDS, _yf_download  # noqa: E402
from risk_engine.storage import DataDir, RawStore  # noqa: E402

from . import yahoo_replay  # noqa: E402

REAL = Path(__file__).resolve().parents[1] / "fixtures" / "real"
FETCHED_ON = "2026-12-07"  # Yahoo back-adjusts Close for every split up to this date

# symbol, fixture, window start, window end (inclusive), event ex-date, ratio the adapter reports
# (Yahoo's own ratio, except BAJFINANCE: Yahoo says 2:1, sources/action_corrections.py fixes it to 10)
CASES = [
    ("TATASTEEL", "TATASTEEL.NS_split_2022-07-28.json", "2022-07-21", "2022-08-02", "2022-07-28", 10.0),
    ("NESTLEIND", "NESTLEIND.NS_split_2024-01-05.json", "2023-12-20", "2024-01-12", "2024-01-05", 10.0),
    ("RELIANCE", "RELIANCE.NS_bonus_2024-10-28.json", "2024-10-21", "2024-11-01", "2024-10-28", 2.0),
    ("BAJFINANCE", "BAJFINANCE.NS_split_bonus_2025-06-16.json", "2025-06-09", "2025-06-20", "2025-06-16", 10.0),
    ("HDFCBANK", "HDFCBANK.NS_bonus_2025-08-26.json", "2025-08-20", "2025-09-02", "2025-08-26", 2.0),
]
IDS = [c[0] for c in CASES]


def _actions() -> dict:
    return json.loads((REAL / "corporate_actions.json").read_text())


def announced_factor_after(symbol: str, trade_date: str) -> float:
    """Product of announced split/bonus factors with ex_date after trade_date, up to FETCHED_ON."""
    f = 1.0
    for a in _actions()["actions"]:
        if a["symbol"] == symbol and trade_date < a["ex_date"] <= FETCHED_ON:
            f *= a["factor"]
    return f


@pytest.fixture()
def store(tmp_path):
    return RawStore(DataDir.open(tmp_path / "d", allow_in_repo=True))


def _parsed(monkeypatch, tmp_path, store, case):
    sym, fixture, start, end, *_ = case
    yahoo_replay.install(monkeypatch, tmp_path, {f"{sym}.NS": yahoo_replay.load_chart(fixture)})
    ad = YahooAdapter(store)
    art = ad.fetch(FetchRequest("yahoo", (f"{sym}.NS",), start, end))[0]
    return ad.parse(store.load(art.fetch_id))


# ---- column names ---------------------------------------------------------------------
def test_yfinance_columns_match_adapter_fields(monkeypatch, tmp_path):
    sym, fixture, start, end, *_ = CASES[1]
    yahoo_replay.install(monkeypatch, tmp_path, {f"{sym}.NS": yahoo_replay.load_chart(fixture)})
    end_excl = (date.fromisoformat(end) + pd.Timedelta(days=1)).isoformat()
    frame = _yf_download([f"{sym}.NS"], start, end_excl)
    assert isinstance(frame.columns, pd.MultiIndex)
    assert set(frame.columns.get_level_values(0)) == set(FIELDS)
    assert set(frame.columns.get_level_values(1)) == {f"{sym}.NS"}


# ---- adapter round trip and split semantics -------------------------------------------
@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_split_reported_on_ex_date_with_true_ratio(monkeypatch, tmp_path, store, case):
    sym, _, _, _, ex_date, ratio = case
    parsed = _parsed(monkeypatch, tmp_path, store, case)
    splits = parsed.actions[parsed.actions["type"] == "split"]
    assert splits[["ex_date", "ratio"]].values.tolist() == [[ex_date, ratio]]
    assert parsed.flags["actions_present"]


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_yahoo_close_is_back_adjusted_no_jump_on_ex_date(monkeypatch, tmp_path, store, case):
    """Close is NOT as-traded: it is continuous across the split (a 2x-10x drop never appears)."""
    ex_date = case[4]
    p = _parsed(monkeypatch, tmp_path, store, case).prices.set_index("trade_date")
    dates = list(p.index)
    i = dates.index(ex_date)
    move = p["close_source"].iloc[i] / p["close_source"].iloc[i - 1] - 1
    assert abs(move) < 0.15


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_adj_close_differs_from_close_only_by_dividends(monkeypatch, tmp_path, store, case):
    """Adj Close / Close is flat across the split day: both carry the same split adjustment."""
    ex_date = case[4]
    p = _parsed(monkeypatch, tmp_path, store, case).prices.set_index("trade_date")
    ratio = p["close_adj"] / p["close_source"]
    i = list(p.index).index(ex_date)
    assert ratio.iloc[i] == pytest.approx(ratio.iloc[i - 1], rel=1e-5)
    assert (ratio <= 1 + 1e-9).all()


def test_close_carries_every_later_split_not_just_the_window():
    """NESTLEIND Jan 2024 closes are divided by 10 (2024 split) AND 2 (2025 bonus)."""
    events = json.loads((REAL / "yahoo" / "split_events_2022-2026.json").read_text())["NESTLEIND.NS"]
    later = [e for e in events.values()
             if pd.Timestamp(e["date"], unit="s", tz="Asia/Kolkata").strftime("%Y-%m-%d") > "2024-01-04"]
    yahoo_factor = 1.0
    for e in later:
        yahoo_factor *= e["numerator"] / e["denominator"]
    assert yahoo_factor == 20.0
    assert announced_factor_after("NESTLEIND", "2024-01-04") == 20.0


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_adapter_ratio_matches_announced_action(case):
    sym, _, _, _, ex_date, ratio = case
    announced = [a for a in _actions()["actions"] if a["symbol"] == sym and a["ex_date"] == ex_date]
    assert [a["factor"] for a in announced] == [ratio]


def test_bajfinance_yahoo_split_event_omits_the_bonus():
    """Known gap: split 1:2 + bonus 4:1 on one ex-date is a x10 change, Yahoo records only 2:1.

    Yahoo's Close is still continuous across the date (see the no-jump test), so the
    price history is adjusted by the full factor while the event understates it.
    Multiplying Yahoo's raw split ratios to rebuild the as-traded close is therefore
    wrong for this stock by a factor of 5. The adapter corrects it (next test).
    """
    events = json.loads((REAL / "yahoo" / "split_events_2022-2026.json").read_text())["BAJFINANCE.NS"]
    yahoo_factor = 1.0
    for e in events.values():
        yahoo_factor *= e["numerator"] / e["denominator"]
    assert yahoo_factor == 2.0
    assert announced_factor_after("BAJFINANCE", "2025-06-13") == 10.0


BAJFINANCE_CASE = next(c for c in CASES if c[0] == "BAJFINANCE")
BAJFINANCE_BHAVCOPY_CLOSE_2025_06_13 = 9331.00  # NSE UDiFF bhavcopy, EQ series, as traded


def test_bajfinance_as_traded_close_rebuilt_from_corrected_ratio(monkeypatch, tmp_path, store):
    """Regression: Yahoo close x adapter split factor must equal the NSE as-traded close.

    With Yahoo's raw 2:1 this gave 1866.20 against 9331.00 (5x off) and a false
    source_mismatch hold. The corrected factor 10 gives 9331.00.
    """
    parsed = _parsed(monkeypatch, tmp_path, store, BAJFINANCE_CASE)
    assert parsed.flags["action_corrections"] == [
        {"symbol": "BAJFINANCE.NS", "ex_date": "2025-06-16", "source_ratio": 2.0, "ratio": 10.0}]
    assert parsed.flags["stale_corrections"] == []
    actions = parsed.actions.assign(instrument_id=1)
    factor = as_traded_factor(actions, 1, "2025-06-13")
    assert factor == 10.0
    close = parsed.prices.set_index("trade_date").loc["2025-06-13", "close_source"]
    assert close * factor == pytest.approx(BAJFINANCE_BHAVCOPY_CLOSE_2025_06_13, rel=0.005)
    # on and after the ex-date Yahoo's close is already as-traded
    assert as_traded_factor(actions, 1, "2025-06-16") == 1.0


@pytest.mark.parametrize("case", [c for c in CASES if c[0] != "BAJFINANCE"], ids=lambda c: c[0])
def test_correct_yahoo_events_are_not_corrected(monkeypatch, tmp_path, store, case):
    parsed = _parsed(monkeypatch, tmp_path, store, case)
    assert parsed.flags["action_corrections"] == []


# ---- symbol change -------------------------------------------------------------------
def test_renamed_symbol_history_moves_to_new_ticker(monkeypatch, tmp_path, store):
    chart = yahoo_replay.load_chart("ETERNAL.NS_rename_2025-03.json")
    first = pd.Timestamp(chart["chart"]["result"][0]["meta"]["firstTradeDate"], unit="s", tz="Asia/Kolkata")
    assert first.strftime("%Y-%m-%d") == "2021-07-23"  # Zomato's listing day: full history under ETERNAL
    yahoo_replay.install(monkeypatch, tmp_path, {"ETERNAL.NS": chart})
    ad = YahooAdapter(store)
    art = ad.fetch(FetchRequest("yahoo", ("ETERNAL.NS",), "2025-03-24", "2025-04-04"))[0]
    prices = ad.parse(store.load(art.fetch_id)).prices
    assert len(prices) == 9 and (prices["close_adj"] == prices["close_source"]).all()


def test_old_symbol_after_rename_is_reported_as_not_yet_available(monkeypatch, tmp_path, store):
    """Current behaviour: yfinance swallows Yahoo's 404 and returns an empty frame."""
    yahoo_replay.install(monkeypatch, tmp_path,
                         {"ZOMATO.NS": yahoo_replay.load_chart("ZOMATO.NS_after_rename_404.json")})
    with pytest.raises(NotYetAvailable):
        YahooAdapter(store).fetch(FetchRequest("yahoo", ("ZOMATO.NS",), "2025-03-24", "2025-04-04"))


@pytest.mark.xfail(strict=True, reason="data-trial finding: a delisted/renamed symbol is retried as "
                                       "NotYetAvailable instead of failing as PermanentSource")
def test_old_symbol_after_rename_should_be_permanent(monkeypatch, tmp_path, store):
    yahoo_replay.install(monkeypatch, tmp_path,
                         {"ZOMATO.NS": yahoo_replay.load_chart("ZOMATO.NS_after_rename_404.json")})
    with pytest.raises(PermanentSource):
        YahooAdapter(store).fetch(FetchRequest("yahoo", ("ZOMATO.NS",), "2025-03-24", "2025-04-04"))


# ---- NSE bhavcopy cross-check (runs once real files are saved) -------------------------
BHAV_FILES = sorted(p for p in (REAL / "nse_bhavcopy").glob("*") if p.suffix in (".csv", ".zip"))


@pytest.mark.skipif(not BHAV_FILES, reason="no real NSE bhavcopy files saved yet (see docs/data-trial.md)")
@pytest.mark.parametrize("path", BHAV_FILES, ids=lambda p: p.name)
def test_bhavcopy_matches_yahoo_close_times_announced_factor(monkeypatch, tmp_path, store, path):
    bhav = parse_bytes(path.read_bytes())
    day = bhav.flags["trade_date"]
    checked = 0
    for case in CASES:
        sym, _, start, end, *_ = case
        if not (start <= day <= end) or sym not in set(bhav.prices["symbol"]):
            continue
        p = _parsed(monkeypatch, tmp_path, store, case).prices.set_index("trade_date")
        as_traded = p.loc[day, "close_source"] * announced_factor_after(sym, day)
        ref = bhav.prices.set_index("symbol").loc[sym, "close_source"]
        assert as_traded == pytest.approx(ref, rel=0.005), f"{sym} {day}"
        checked += 1
    assert checked, f"{path.name}: no trial stock traded on {day} inside a fixture window"
