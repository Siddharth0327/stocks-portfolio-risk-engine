# Phase-0 data trial (technical design §16, milestone 1)

**Status:** Yahoo half done on real data (2026-12-07). NSE bhavcopy half pending: needs the files listed below.

## What was fetched

Real Yahoo v8 chart responses (the endpoint `yfinance` itself calls), daily bars, `events=div,split`, `includeAdjustedClose=true`, fetched on 2026-12-07. Saved under `tests/fixtures/real/yahoo/`. Only cosmetic live-quote fields were dropped from `meta`; prices, timestamps and events are verbatim.

| Stock | Event | Ex-date | Announced factor | Yahoo split record |
|---|---|---|---|---|
| TATASTEEL | split, FV 10 to 1 | 2022-07-28 | 10 | 10:1 |
| NESTLEIND | split, FV 10 to 1 | 2024-01-05 | 10 | 10:1 |
| RELIANCE | 1:1 bonus | 2024-10-28 | 2 | 2:1 |
| BAJFINANCE | split FV 2 to 1 + 4:1 bonus | 2025-06-16 | 10 | **2:1 only** |
| NESTLEIND | 1:1 bonus | 2025-08-08 | 2 | 2:1 |
| HDFCBANK | 1:1 bonus | 2025-08-26 | 2 | 2:1 |
| ZOMATO to ETERNAL | symbol change | 2025-04 | n/a | history moved to ETERNAL.NS |

Announced factors are in `tests/fixtures/real/corporate_actions.json`, marked `announced` until bhavcopy confirms them.

Tests: `tests/source_contract/test_real_data_trial.py` replays the saved responses through the real `yfinance` (1.8.0) `yf.download(auto_adjust=False, actions=True)` and the real `YahooAdapter`, offline.

## Findings

1. **Column names confirmed.** `yf.download(..., auto_adjust=False, actions=True, group_by="column")` returns a (field, symbol) MultiIndex with exactly `Adj Close, Close, Dividends, High, Low, Open, Stock Splits, Volume`, matching `FIELDS` in `sources/yahoo.py`.
2. **Yahoo `Close` is not as-traded.** It is back-adjusted for splits and bonuses, so it is continuous across every ex-date tested. `Adj Close` adds only the dividend adjustment: `Adj Close / Close` is flat across split days.
3. **Bonuses are reported as splits.** A 1:1 bonus shows up as a `2:1` split in `Stock Splits` on the ex-date, dated in IST. No separate bonus type exists, so the adapter's `split` action type covers both.
4. **The adjustment depends on the fetch date.** NESTLEIND closes from Jan 2024 are divided by 20 (the 2024 split and the 2025 bonus). To rebuild an as-traded close you need every split from the trade date up to the day of the fetch, not just the ones in the requested window. `as_traded_factor` in `quality/rules.py` does this only if the full action history is loaded; a windowed fetch alone will produce false `source_mismatch` holds.
5. **Yahoo can understate a combined action (BAJFINANCE).** Split plus bonus on one ex-date was a x10 change, but Yahoo records only `2:1`. Its `Close` is still continuous across the date, so the prices carry the full adjustment while the event understates it by 5x. Rebuilding as-traded closes from Yahoo's raw split ratios is wrong for this stock (1866.20 vs the NSE close 9331.00 on 2025-06-13). **Fixed:** `sources/action_corrections.py` keeps an evidence-backed list of known Yahoo action errors, and `YahooAdapter.parse` replaces the ratio (BAJFINANCE 2025-06-16: 2 to 10) while Yahoo still reports the wrong one, recording each change in the parse flags. An independent NSE corporate-action feed would remove the need for a hand-kept list.
6. **Symbol change.** After ZOMATO became ETERNAL, Yahoo serves the full history (from the 2021-07-23 listing) under `ETERNAL.NS`, and `ZOMATO.NS` returns 404 "possibly delisted". `yfinance` swallows the 404 and returns an empty frame, so the adapter raises `NotYetAvailable`, which is retryable. It should be a permanent error that prompts a symbol mapping (strict `xfail` test records this).
7. **Access.** Yahoo answered without a crumb or cookie for the chart endpoint. No rate limiting seen at ~10 requests. Terms of use were not reviewed in this trial and remain open.

## Pending: NSE bhavcopy cross-check

NSE blocks automated download from the cloud sandbox (and the design keeps bhavcopy as a manual import anyway). Download these daily files from NSE's "All Reports" page and drop them, unchanged, in `tests/fixtures/real/nse_bhavcopy/`:

| Date | Format | Checks |
|---|---|---|
| 2022-07-27, 2022-07-28 | legacy `cmDDMONYYYYbhav.csv.zip` | TATASTEEL |
| 2024-01-04, 2024-01-05 | legacy | NESTLEIND |
| 2024-10-25, 2024-10-28 | UDiFF `BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip` | RELIANCE |
| 2025-06-13, 2025-06-16 | UDiFF | BAJFINANCE |
| 2025-08-25, 2025-08-26 | UDiFF | HDFCBANK |

`test_bhavcopy_matches_yahoo_close_times_announced_factor` then checks, for each file, Yahoo close x announced factor against the bhavcopy close within 0.5%, and the bhavcopy parser's column names against the real layouts. The full-market files can be trimmed to the trial symbols before committing.

## Open items

- Confirm the announced factors (and the exact ZOMATO to ETERNAL date) from the bhavcopy files.
- Decide whether to replace the hand-kept correction list (finding 5) with an NSE corporate-action feed.
- Classify an empty `yfinance` frame for a known-delisted symbol as permanent (finding 6).
- Review Yahoo and NSE terms of use.
