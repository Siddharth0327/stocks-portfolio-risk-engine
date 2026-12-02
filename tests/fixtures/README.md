All files here are SYNTHETIC. They exercise parsing and rules; they are not real market data
and do not prove how Yahoo or NSE actually behave (that is the data trial's job).
- yahoo_ABC.csv: table shaped like yfinance history(auto_adjust=False, actions=True). ABC has a
  2-for-1 split on 2026-11-19; old Close values are shown restated (halved), Adj Close also.
- bhavcopy_2026-11-18.csv / _2026-11-20.csv: UNVERIFIED UDiFF-style layout, unadjusted closes.
