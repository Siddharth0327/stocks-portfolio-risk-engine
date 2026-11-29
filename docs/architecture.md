# Portfolio Risk Engine — Product & System Architecture

**Status:** Proposed design baseline — not yet implemented or performance-validated  
**Date:** 2026-11-29  
**Target:** Private, end-of-day risk analytics for NSE cash-equity portfolios

## 1. Product intent

Build an automated, user-controlled portfolio risk engine. It collects market data, preserves source evidence, validates and reconciles feeds, transforms prices into analytical inputs, calculates risk forecasts, validates those forecasts, and publishes traceable results through a UI.

The system forecasts **risk, not prices**, and does not place, modify, or recommend trades. The first release is for one user on one Linux machine, with a clean path to an always-on server and multiple users later.

## 2. Scope, assumptions and unresolved decisions

Items marked **assumption** are defaults to validate, not settled requirements.

| Area | V1 baseline | Status |
|---|---|---|
| User | One private user checking holdings and testing what-if changes | Assumption |
| Instruments | NSE-listed cash equities, long-only; no shorts | Assumption |
| Forecasts | 1-day volatility, VaR and CVaR | Assumption |
| Data cadence | End of day | Assumption |
| Scale | Up to 500 stocks, 10 years of history, a few portfolios | Assumption |
| Hosting | Local computer first; ₹0 added hosting/data budget target | Assumption |
| Automation | Scheduled, startup catch-up and manual Run now | Requirement |
| Publication | Auto-publish only when checks pass; manual approval mode available | Proposed default |
| Data sources | Yahoo Finance/yfinance primary; NSE bhavcopy reference, initially manual import | Proposed, must validate |

Open decisions before calling the design final:
1. Is catch-up after the laptop returns online sufficient, or must runs complete while it is off?
2. Is the application permanently single-user/private, or will other users access it?
3. Do source terms, coverage, corporate-action adjustments and rate limits support the intended use?
4. Should every publication require approval, or should clean runs auto-publish? Proposed default: auto-publish clean runs, manual review for exceptions.

## 3. Architecture principles

- Preserve source observations; never silently overwrite raw evidence.
- Separate raw, staged, curated, feature and result layers.
- Make every stage deterministic and replayable from stored inputs.
- Treat data quality and lineage as first-class outputs.
- A questionable value is quarantined/held; it must not silently become tomorrow's accepted baseline.
- Never average conflicting feeds or switch sources silently.
- Publish atomically: users see the previous verified snapshot until a new snapshot is fully verified.
- One pipeline implementation serves scheduled runs, UI-triggered runs and previews.
- Keep calculations independent of UI, source adapters and storage.
- Optimize with measurements before adding distributed infrastructure.
- No trading functionality in V1.

## 4. System overview

```text
                 systemd timer / startup catch-up / UI "Run now"
                                  |
                              Run queue
                                  |
                           Single worker
                                  |
     +----------------------------+-----------------------------+
     |                            |                             |
  Yahoo primary             NSE reference                  Manual inbox
  (yfinance)                (bhavcopy import)              (NSE file)
     |                            |                             |
     +------------- Raw immutable/versioned artifacts ---------+
                                  |
                              Standardize
                                  |
                        Quality + reconciliation
                           /              \
                    Findings             Valid data
                       |                    |
                  Review queue          Curate/version
                       |                    |
                 User decisions       Returns + weights
                                            |
                                      Risk models
                                            |
                                      Backtesting
                                            |
                                    Verify + manifest
                                            |
                               Atomic publication pointer
                                            |
                        Streamlit UI / results / what-if
```

Both the scheduled trigger and the UI enqueue request use the same queue and worker. The UI never performs long-running data collection inside a page request.

### Main components

| Component | Responsibility |
|---|---|
| Streamlit UI | Holdings, settings, Run now, progress, results, reviews, what-if, history and rollback |
| Service layer | Validates commands and performs all control-database writes |
| SQLite | Holdings, settings versions, queue, run state, findings, decisions, audit and publication pointers |
| Worker | Owns the pipeline and all writes to raw/derived market data and results |
| Parquet + PyArrow | Immutable, versioned analytical datasets |
| DuckDB (in-memory/read-only query use) | Efficient analytical queries over Parquet |
| risk_engine library | Shared calculations used by worker and what-if service |
| systemd | Starts services and schedules catch-up/daily requests |

## 5. Data architecture

| Layer | Contents | Mutability rule |
|---|---|---|
| Raw | Source payload/serialized response, request metadata, fetch time, checksum | Append-only |
| Staged | Standardized columns/types and source-level observations | Rebuildable from raw |
| Quality | Findings, comparisons and user decisions | Findings retained; decisions append-only |
| Curated | Accepted market prices, corporate actions and approved corrections | New version per run |
| Features | Returns and model inputs | Tied to a curated data version |
| Results | Risk metrics, backtests and forecast log | Immutable run output; visible only after publication |

SQLite holds mutable control records. Parquet files are written once. The UI reads a published snapshot; the worker writes new files and advances the pointer only after verification.

## 6. Market data strategy

### Primary: Yahoo Finance through yfinance
Candidate for free historical prices and corporate actions, but it is an unofficial integration. Live access, stability, rate limits, adjustment semantics and permitted use must be tested. Request unadjusted fields and corporate actions (`auto_adjust=False`) so the engine can distinguish source close from adjusted series; do not assume Yahoo's `Close` is an as-traded close without validating known corporate actions.

### Reference: NSE bhavcopy
Use daily close, volume and instrument presence to cross-check the primary feed. Until automated access is confirmed to be permitted, the V1 default is manual download and UI import. Validate file schema, size, date, checksum and instrument mapping.

### Backup candidate: Upstox
Potential automated reference/alternative, not selected. Requires an account/token and validation of terms, history, adjustments (splits/bonuses/dividends), sign-in and independence from the primary feed.

### Reconciliation rules
- Match by ISIN where available; otherwise use a reviewed, date-effective symbol map. Also match exchange and trading date.
- Compare like with like: market close to market close. Never compare dividend-adjusted prices with bhavcopy close.
- Starting threshold: a held-stock close mismatch greater than 0.5% creates a hold for review; smaller differences beyond rounding are logged. Tune only after data trial.
- Volume mismatch warns; corporate actions require separate checks against trusted announcements.
- Agreement reduces risk but does not prove correctness; feeds can share errors.
- Never average values or silently substitute a source.
- If reference data is unavailable after retries, label not cross-checked and hold for review/explicit reasoned approval.
- If primary data is unavailable, keep the last published result; do not auto-switch.

## 7. Pipeline

1. **Plan** — use exchange calendar, holdings and accepted baseline to identify missing sessions and affected instruments.
2. **Collect** — fetch within source limits; save each source artifact and metadata before parsing.
3. **Standardize** — parse saved artifacts, normalize dates, types, symbols and instrument IDs.
4. **Check** — schema/integrity checks, source reconciliation, corporate-action and anomaly rules.
5. **Curate** — apply only approved data decisions/corrections; create candidate data version.
6. **Transform** — compute total returns, latest position values and current weights.
7. **Calculate** — volatility, VaR/CVaR, backtests and forecast log.
8. **Verify** — completeness, unique keys, ranges, checksums, lineage and manifest.
9. **Publish or hold** — publish eligible portfolio outcomes atomically; preserve previous publication for held/blocked outcomes.

A stock-level issue should produce a finding and affect only portfolios holding that stock. A source-wide/schema failure blocks the run. Missing prices are never forward-filled; instruments are never silently dropped. A partial preview must be explicitly selected, labelled partial and never published as a complete portfolio.

## 8. Data quality starting rules

Thresholds below are initial engineering defaults, not market rules.

| Condition | Initial rule | Outcome |
|---|---|---|
| Wrong schema, duplicate key, non-positive price | Any occurrence | Block |
| Held stock missing expected latest price | After retries | Block affected portfolio |
| Non-held stock missing latest price | Not held | Warn and mark stale |
| Unexplained move | Daily move >20% without matching action | Hold |
| Revised history | Change beyond rounding tolerance without matching action | Hold |
| Stale unchanged price | Same close for 5 sessions | Warn |
| Insufficient history | Fewer returns than model window requires | Block affected portfolio |
| Unexpected trading date | Date absent from calendar | Hold |
| Source mismatch/reference unavailable | Reconciliation rules | Hold or warn |

Current weights are quantity × latest market close divided by total holdings value. Cash is outside V1. Today's weights applied to historical stock returns are a hypothetical current-portfolio risk history, not actual historical portfolio performance.

## 9. Risk modelling approach

Start with transparent baselines; a more complex model must outperform them on untouched, point-in-time-safe data.

| Stage | Volatility | VaR/CVaR |
|---|---|---|
| First | 250-session rolling standard deviation; EWMA (λ=0.94) | Historical and normal VaR; historical CVaR |
| Next | GARCH | Filtered historical simulation |
| Later | ML volatility forecasts | Only if they pass the same out-of-sample tests |

- No look-ahead in feature construction, fitting, tuning or scoring.
- Walk-forward evaluation; keep a final untouched test period.
- VaR: Kupiec unconditional coverage and Christoffersen independence tests.
- Volatility: compare forecast errors (e.g. QLIKE) against baselines.
- Log each forecast when issued; score later without overwriting after revisions.
- Show tail counts. With 250 observations, 95% CVaR has only about 12–13 tail observations; 99% has about 2–3.
- Point-in-time and survivorship limitations must be disclosed. A backtest using today's revised history or only surviving listings is not a full historical simulation.
- A 250-observation covariance matrix for 500 stocks is rank-deficient. Portfolio VaR from the portfolio return series does not require matrix inversion. Before stock-level risk contributions, compare shrinkage and EWMA covariance estimators.
- New models run beside the live model and require user approval before promotion.

## 10. Automation and user control

Triggers: configurable daily schedule, startup catch-up and UI Run now. Proposed initial schedule: 20:00 Asia/Kolkata, adjusted after observing data availability.

| Situation | Engine behaviour | User control |
|---|---|---|
| New EOD data expected | Schedule and retry temporary not-yet-available responses | Pause/resume schedule |
| Machine was off | Persistent timer and worker catch-up find all missing sessions | Run now or pause |
| Duplicate click/schedule | Merge duplicate queued requests; one worker/run at a time | Inspect active run |
| Temporary failure | Up to 3 retries with increasing delay/jitter | Cancel/retry |
| Suspicious data | Hold affected outcome; retain previous publication | Accept/reject with reason |
| Invalid data/schema | Block; do not publish | Fix/refetch and rerun |
| Model/settings change | Preview and compare beside live model | Approve promotion |
| Rollback | Restore earlier verified publication; pause auto-publish | Resume explicitly |

Controls: pause/resume automation, configure run time, Run now, preview, cancel, retry, manual-approval mode, holdings/settings management, finding review, publication approval/rejection and rollback. Every trigger, override, decision and setting change is audited. A powered-off laptop cannot run jobs or send alerts.

## 11. Performance and scaling

At the assumed scale, 500 stocks × approximately 2,500 sessions is about 1.25 million price rows. Start with a single machine, Python, Parquet and DuckDB; no Spark, Kafka, Airflow or GPU is justified before measurement.

Proposed, untested targets:
- Daily run: within 15 minutes after required data is available, excluding downtime and human review.
- Saved-result reads: p95 under 200 ms.
- What-if calculation: p95 under 1 second.

Performance techniques: precompute standard results, batch source requests with limited concurrency, process only affected stocks/portfolios, invalidate dependent rolling windows on revisions, use vectorized arrays, read only needed columns, cache what-if inputs by snapshot, reuse unchanged Parquet files by reference, and profile before parallelizing.

Benchmark on target hardware at 500 × 10 years and 2,000 × 10 years. Record p50/p95 stage durations, peak memory and disk, cold/warm cache, daily increment and full rebuild. Measure network/source time separately from compute and UI rendering.

Scale only when evidence requires it:
- Other users: FastAPI, authentication and server database (e.g. PostgreSQL).
- Must run while laptop is off: always-on server.
- Storage outgrows one machine: object storage for Parquet.
- Complex dependencies: consider Airflow.
- Compute bottleneck: profile/optimize, then parallel/distributed processing.

## 12. Security, operations and recovery

- Bind local UI explicitly to `127.0.0.1`.
- Keep tokens, holdings, databases and downloaded market data outside Git; use a data directory excluded from version control.
- Never log credentials or holdings. Use structured JSON logs and rotation.
- Back up SQLite via its backup API plus every referenced raw artifact, manifest and published snapshot to separate storage. Practise restore and checksum verification.
- Limit upload size and archive expansion; validate file content and generate stored filenames.
- Keep migration scripts numbered; back up before migrations.
- Do not prune artifacts referenced by published results or manifests.

## 13. Build phases and exit criteria

| Phase | Build | Exit criteria |
|---|---|---|
| 0. Data trial | Yahoo + NSE samples; splits, bonuses, dividends, symbol changes, new listing | Adjustment semantics independently verified; terms and limits understood |
| 1. Data foundation | Domain types, SQLite migrations, paths, manifests, calendar, adapters, raw/staged storage, quality rules | Reruns idempotent; revised history rebuilds correctly |
| 2. Risk core | Returns, quantity-derived weights, baselines, walk-forward validation | Hand/independent calculations match; no look-ahead |
| 3. Control/automation | Queue, worker, lock, retries, catch-up, audit, publish/rollback | Failure tests preserve published snapshot |
| 4. UI | Holdings, run controls, results, health, review, history, what-if | Routine use needs no terminal commands |
| 5. Hardening | Benchmarks, backup/restore, security and operational tests | Targets met or deliberately revised |
| 6. Advanced models | GARCH, filtered simulation, covariance and risk contribution | Promote only if better on untouched data |

## 14. Relationship to the existing prototype

The merged `engine-v1` code is a prototype, not this architecture. Its 22 tests passed at the time it was built, but the architecture still requires:
- Keep and review volatility, drawdown, VaR, CVaR and Kupiec calculations.
- Keep weighted portfolio returns for current-weight simulation; add quantity-derived drifting weights.
- Replace all-or-nothing missing-price validation with instrument/portfolio-scoped findings.
- Replace the adjusted-close-only Yahoo loader with raw evidence, corporate-action-aware staging and verified adjustment logic.
- Keep CLI reporting as a developer tool while building the worker/UI.

**Do not treat the prototype's passing tests as proof that the full design is implemented.** The new architecture is a proposed target; phase 0 is the first implementation gate.
