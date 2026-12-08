# Portfolio Risk Engine — Technical Design

**Status:** Proposed implementation specification; validate during data trial and implementation.  
**Companion:** [Product and system architecture](architecture.md)

## 1. Runtime topology and technology

One Python codebase exposes three entry points. Only the worker writes market data and result files.

| Concern | V1 choice |
|---|---|
| Runtime | Python 3.11+ with pinned dependencies |
| Numeric/data processing | NumPy, pandas, SciPy |
| File format | Parquet via PyArrow |
| Analytical queries | DuckDB, in-memory/read-only against Parquet |
| Control state | SQLite, WAL, foreign keys, short transactions, busy timeout |
| Validation/configuration | Pydantic |
| UI | Streamlit |
| Tests | pytest; Hypothesis as a development helper |
| Scheduler/service manager | systemd user units on Linux |
| Primary source | Yahoo Finance through yfinance |
| Reference source | NSE bhavcopy manual import initially |
| Code/CI | Git, GitHub, GitHub Actions |
| Quality helpers | Ruff, mypy, pip-tools |

Possible later additions: Upstox after source/terms validation; `arch` for GARCH; scikit-learn only for validated ML; FastAPI/PostgreSQL for multi-user access; Docker for repeatable deployment; Airflow only if dependency orchestration becomes complex. No Spark, Kafka, GPU or Airflow is needed for the initial size without benchmark evidence.

### Processes

| Process | Lifetime | Writes |
|---|---|---|
| `risk-worker` | Long-running | Raw/derived files, run state and publications |
| `risk-ui` | Long-running | Through service layer: holdings, settings, requests, decisions, rollback, inbox and audit |
| `risk-enqueue` | One-shot, timer-triggered | A queued run request |

UI pages must not execute SQL directly. They call service functions. Rollback calls the same guarded publication service used by the worker.

## 2. Proposed source tree

```text
src/risk_engine/
  domain/       # types, enums, errors; no I/O
  calc/         # returns, volatility, VaR/CVaR, backtest, covariance
  sources/      # protocols, yahoo, bhavcopy; upstox only later
  quality/      # rules, reconciliation, finding decisions
  pipeline/     # runner, stages, manifests, publication
  storage/      # SQLite, migrations, Parquet, paths
  services/     # portfolios, runs, reviews, results, what-if
  ui/           # Streamlit pages; service calls only
  cli/          # worker, enqueue, backup/restore
tests/
  unit/
  property/
  source_contract/
  pipeline/
  failure/
  performance/
deploy/systemd/
docs/
```

Dependencies point inward: `domain` and `calc` import nothing from storage, sources or UI. Source adapters and storage implement contracts consumed by pipeline/services.

## 3. Data directory and file layout

Set `RISK_DATA_DIR` to an absolute path outside the repository. The path is mandatory; fail fast if it is missing or unwritable.

```text
$RISK_DATA_DIR/
  control.db
  inbox/                                  # manual uploads awaiting validation/import
  raw/source=<source>/fetch_date=<date>/<fetch_id>/
    payload
    meta.json                             # request, fetch time, checksum, parser/source version
  datasets/<table>/year=<yyyy>/<file_id>.parquet
  manifests/data/<data_version>.json
  manifests/run/<run_id>.json
  runs/<run_id>/attempt=<n>/               # stage outputs
  results/<run_id>/                        # verified, immutable output
  logs/
```

A data version is a manifest of files. Reuse unchanged files by reference; rewrite only affected year partitions. Raw files and published outputs are immutable. Clean only unreferenced intermediate artifacts after a safe retention check.

## 4. Control database

Store timestamps in UTC; exchange trading dates are plain ISO dates. Enable foreign keys, WAL mode and a busy timeout. Use short write transactions; use `BEGIN IMMEDIATE` when claiming a run or publishing.

Core schema (migration files are authoritative; this is the design contract):

```sql
CREATE TABLE instruments (
  instrument_id INTEGER PRIMARY KEY,
  isin TEXT,
  exchange TEXT NOT NULL,
  active_from TEXT,
  active_to TEXT
);

CREATE TABLE symbol_map (
  instrument_id INTEGER NOT NULL REFERENCES instruments,
  source TEXT NOT NULL,
  symbol TEXT NOT NULL,
  valid_from TEXT NOT NULL,
  valid_to TEXT,
  PRIMARY KEY (source, symbol, valid_from)
);

CREATE TABLE portfolios (
  portfolio_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  holdings_version INTEGER NOT NULL,
  auto_publish INTEGER NOT NULL DEFAULT 1,
  paused_reason TEXT
);

CREATE TABLE holdings (
  portfolio_id INTEGER NOT NULL REFERENCES portfolios,
  version INTEGER NOT NULL,
  instrument_id INTEGER NOT NULL REFERENCES instruments,
  quantity INTEGER NOT NULL CHECK (quantity > 0),
  PRIMARY KEY (portfolio_id, version, instrument_id)
);

CREATE TABLE settings_versions (
  version INTEGER PRIMARY KEY,
  body_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE runs (
  run_id TEXT PRIMARY KEY,
  trigger TEXT NOT NULL,
  mode TEXT NOT NULL CHECK (mode IN ('normal','preview')),
  state TEXT NOT NULL CHECK (state IN ('queued','running','completed','failed','cancelled')),
  dedupe_key TEXT NOT NULL,
  as_of_date TEXT NOT NULL,
  cancel_requested INTEGER NOT NULL DEFAULT 0,
  heartbeat_at TEXT,
  data_version TEXT,
  settings_version INTEGER,
  code_commit TEXT,
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX one_queued ON runs(dedupe_key) WHERE state='queued';
CREATE UNIQUE INDEX one_running ON runs(state) WHERE state='running';

CREATE TABLE run_steps (
  run_id TEXT REFERENCES runs,
  step TEXT,
  attempt INTEGER,
  state TEXT,
  input_hash TEXT,
  output_ref TEXT,
  error_code TEXT,
  started_at TEXT,
  ended_at TEXT,
  PRIMARY KEY (run_id, step, attempt)
);

CREATE TABLE portfolio_outcomes (
  run_id TEXT REFERENCES runs,
  portfolio_id INTEGER REFERENCES portfolios,
  holdings_version INTEGER NOT NULL,
  state TEXT NOT NULL CHECK (
    state IN ('passed','awaiting_review','blocked','published','rejected','superseded')
  ),
  PRIMARY KEY (run_id, portfolio_id)
);

CREATE TABLE quality_findings (
  finding_id INTEGER PRIMARY KEY,
  run_id TEXT REFERENCES runs,
  fingerprint TEXT NOT NULL,
  rule TEXT,
  severity TEXT,
  instrument_id INTEGER,
  trade_date TEXT,
  detail_json TEXT
);

CREATE TABLE finding_decisions (
  decision_id INTEGER PRIMARY KEY,
  fingerprint TEXT NOT NULL,
  decision TEXT CHECK (decision IN ('accept','reject')),
  reason TEXT NOT NULL,
  actor TEXT NOT NULL,
  decided_at TEXT NOT NULL
);

CREATE TABLE publications (
  publication_id INTEGER PRIMARY KEY,
  portfolio_id INTEGER NOT NULL,
  run_id TEXT NOT NULL,
  action TEXT NOT NULL,
  published_at TEXT NOT NULL
);

CREATE TABLE current_publication (
  portfolio_id INTEGER PRIMARY KEY,
  publication_id INTEGER NOT NULL REFERENCES publications
);
```

`publications` is append-only history. `current_publication` is the single pointer per portfolio. Add indexes for run state/creation time, findings by fingerprint/status, and publication history as query patterns are implemented. Migrations are numbered SQL files tracked with `PRAGMA user_version`; back up before each migration.

## 5. Parquet datasets

| Dataset | Unique key | Columns |
|---|---|---|
| prices | instrument_id, trade_date, source | close_source, close_adj (nullable for bhavcopy), volume, fetch_id |
| corporate_actions | instrument_id, ex_date, type, source | ratio, cash_amount (nullable as appropriate), source |
| returns | instrument_id, trade_date | total_return |
| source_comparisons | instrument_id, trade_date, field | primary_value, reference_value, factor, relative_diff, outcome |
| risk_results | portfolio_id, metric, confidence, horizon, run_id | value, as_of_date, tail_count, window, model_version, status |
| forecast_log | forecast_id | portfolio_id, origin_date, target_date, metric, confidence, value, model_version, run_id |
| forecast_realized | forecast_id/target | realized value and scoring metadata |

Missing values are null, never sentinel numbers. `close_source` is exactly what the source reported; it may already have split adjustment. Preserve source identity and adjustment basis in metadata. Never conflate market close used to value holdings with adjusted close used to calculate total returns.

## 6. Data versioning and review decisions

Each run creates a candidate data version from the last accepted baseline plus new fetches. Preview runs never advance the accepted baseline.

- A value with no unresolved hold/block can enter the accepted baseline.
- For an unresolved key, preserve the prior accepted value or no value; do not silently accept the candidate.
- Keep candidate values available for clearly labelled held previews.
- Fingerprint a finding from rule ID/version, instrument, date and observed values.
- Re-raise unresolved findings on later runs.
- Persist decisions; do not ask again unless observed values or rule version changes.
- If revised history is unresolved, retain the entire previous accepted history for that instrument. Never mix adjustment bases.
- Data decision applies to a finding across portfolios holding that instrument. Publication approval applies to one portfolio outcome. Store these separately even if UI presents them together.
- Missing reference feed creates findings for relevant stock/date pairs. Importing a reference file queues a fresh comparison run. Blocked findings cannot be accepted.

## 7. Typed interfaces and stage contracts

Illustrative Python protocol contracts:

```python
class SourceAdapter(Protocol):
    name: str
    capabilities: frozenset[Capability]  # HISTORY, ADJUSTED, ACTIONS, EOD_CLOSE

    def fetch(self, request: FetchRequest) -> list[RawArtifact]: ...
    def parse(self, artifact: RawArtifact) -> ParsedData: ...  # pure; no network


class Rule(Protocol):
    rule_id: str
    version: int

    def evaluate(self, ctx: CheckContext) -> list[Finding]: ...


class Stage(Protocol):
    name: str

    def input_hash(self, ctx: RunContext) -> str: ...
    def run(self, ctx: RunContext, out_dir: Path) -> StageOutput: ...
```

Fetch must save bytes or the source library's returned data before parsing. With yfinance this may be a serialized response table rather than original wire bytes; document that limitation. Parsing must be repeatable offline from saved artifacts. The bhavcopy adapter validates size, schema, trade date and checksum.

Use typed adapter errors: `Transient`, `RateLimited`, `AuthRequired`, `NotYetAvailable`, `SchemaChanged`, `PermanentSource`.

| Stage | Inputs | Outputs | Run-failing condition |
|---|---|---|---|
| plan | calendar, holdings, accepted version | fetch requests | calendar cannot cover target date |
| collect | requests | raw artifacts | primary source fails as a whole after retries |
| standardize | raw artifacts | typed tables | schema changed |
| check | tables, accepted version, decisions | findings, comparisons | a check cannot execute |
| curate | tables, decisions | candidate version | integrity failure |
| transform | candidate, holdings | returns, weights | internal error |
| calculate | returns, weights, settings | results, backtests | internal error |
| verify | outputs, manifest | verified result set | checksum/key/range failure |
| publish | outcomes | pointer updates | transaction failure |

Bad data for one stock produces findings, not a failed run. Reference-source failure creates not-cross-checked findings, not a source-wide run failure. Each stage writes to its attempt folder. Its input hash includes input checksums, settings, rule/model versions and code commit. Resume only when hash and output checksum both match. A rerun after refetch creates a new run.

## 8. Worker loop, locking and idempotency

1. Acquire an exclusive OS file lock at startup; exit if another worker owns it.
2. With lock held, mark abandoned running jobs failed and queue a recovery run that can reuse verified stages.
3. Unless automation is paused, enqueue catch-up when exchange sessions are missing.
4. Claim oldest queued run inside `BEGIN IMMEDIATE`.
5. Execute stages in order. Update heartbeat from a separate thread. Check cancellation between batches/stages.
6. Record per-portfolio outcome; publish eligible outcomes; complete run.

A stale heartbeat informs the UI but does not prove worker ownership; the OS lock is authoritative. A Run now request matching a queued run returns/displays that existing run. Deduplication keys prevent duplicate queued requests. Only one run may be in running state.

## 9. Safe publication and rollback

1. Write output and manifest to attempt directory; flush files and directories.
2. Verify row counts, unique keys, value ranges and checksums.
3. Rename to `results/<run_id>/` on the same filesystem; flush parent directory.
4. Begin immediate SQLite transaction with `synchronous=FULL`.
5. Recheck cancellation, holdings/settings versions, newer evaluated normal run and unresolved findings.
6. For automatic publication require normal mode, global automation enabled, portfolio auto_publish enabled and no rollback pause. For manual mode require explicit approval.
7. Append publication record, move current pointer, update outcome and audit event.
8. Commit.

A crash before commit leaves the old pointer. Orphaned files can be cleaned later. Rollback uses the same transaction toward an earlier verified result, sets an auto-publish pause reason and skips freshness checks. UI clearly marks rollback, including any holdings mismatch.

## 10. Retry policy and concurrency

| Error | Behaviour |
|---|---|
| Transient | Up to 3 retries, increasing delay with random jitter |
| RateLimited | Honour source wait time within run time limit |
| NotYetAvailable | Retry within limit, then create missing-data findings |
| AuthRequired | Do not retry; request user sign-in/action |
| SchemaChanged / PermanentSource | Do not retry unchanged |

Exhausted primary-source errors fail the run. Exhausted reference-source errors create findings. Start with at most 4 concurrent fetches, subject to source limits. Keep calculations in one process until profiling demonstrates a need.

## 11. Calculation definitions

Let (P_{i,t}) be adjusted close, (q_i) quantity, (C_i) latest market close, (w_i) current weight, (r_{i,t}) asset return and (alpha=1-	ext{confidence}).

| Metric | Definition |
|---|---|
| Asset total return | (r_{i,t}=P_{i,t}/P_{i,t-1}-1), only for consecutive exchange sessions |
| Current weight | (w_i=q_i C_i / \sum_j q_j C_j) |
| Current-weight historical portfolio return | (R_t=\sum_i w_i r_{i,t}) using today's weights |
| Rolling volatility | Sample SD of last 250 returns (n−1); annualize by \(\sqrt{252}\) when requested |
| EWMA variance | (v_{t+1}=\lambda v_t+(1-\lambda)R_t^2), zero-mean assumption, λ=0.94 |
| Historical VaR | Negative α-quantile of portfolio returns, linear interpolation |
| Historical CVaR | Negative mean of returns at/below that quantile |
| Normal VaR | \(-[\mu+z_\alpha\sigma]\) |
| QLIKE | Mean of (R_t^2/v_t+\ln v_t); lower is better |

EWMA initialization: mean squared returns over first 30 fitting observations; update after initialization. A 250-return window requires 251 consecutive prices. A 250-day backtest needs another 250 returns. Missing return in a held stock's required window blocks that portfolio; do not silently drop dates. Confirmed suspensions need a separately approved rule.

Show observation count and tail count with each estimate. Kupiec tests breach frequency (χ², 1 df). Christoffersen independence test evaluates dependence between breach/no-breach states (1 df); report not informative when breaches are too sparse. Keep two distinct histories: (a) backtest applying today's weights to historical returns, and (b) forecast log of forecasts actually made at the time. Label them separately. A forecast created/published after target outcome became available is not a live forecast. Catch-up fills data, not the historical live forecast record. Store float64; round only in UI.

## 12. Service/API contracts for UI

Pages call service functions, never SQL:

| UI page | User actions/data | Service contract examples |
|---|---|---|
| Overview | Current figures, as-of date, freshness and warnings | `get_current_results()` |
| Portfolios | Upload/edit holdings | `save_holdings(version, holdings)` |
| What-if | Temporary quantities and comparison | `simulate(snapshot_id, proposed_holdings)` |
| Runs | Run now, preview, cancel, retry, progress | `request_run()`, `cancel_run(run_id)`, `get_run(run_id)` |
| Reviews | Finding detail, both source values, approve/reject | `decide_finding(...)`, `approve(...)`, `reject(...)` |
| History | Publication list and rollback | `list_publications()`, `rollback(publication_id, reason)` |
| Settings/health | Schedule, pause, thresholds, imports and failures | `update_settings(expected_version, ...)`, `import_file(...)` |

Writes carry the version the user viewed; stale versions are rejected. Poll run progress about every 2 seconds while active. What-if reads one publication snapshot from start to finish, caches arrays by data version with a size limit, and calculates proposed weights/results per request. A stock not present in loaded data cannot be simulated until collected. Retrying from a failed step creates a new run reusing matching stage outputs.

## 13. Configuration and deployment

| Setting | Starting value |
|---|---|
| Confidence | 0.95, 0.99 |
| Model window | 250 sessions |
| Unexplained move threshold | 20% |
| Source mismatch threshold | 0.5% |
| Schedule | 20:00 Asia/Kolkata (validate actual data availability) |
| Retries / concurrent fetches | 3 / 4 |
| Schedule pause | Off |
| Data directory | Required `RISK_DATA_DIR` |
| Tokens | None for initial Yahoo/manual-NSE flow; future secrets in private env file |

Changing schedule must go through one narrow service function that accepts a validated time. Pausing prevents scheduled enqueue and startup catch-up; Run now remains available. A queued scheduled run may be cancelled.

Linux systemd user-unit outlines (the installable units, timers and install script are in `deploy/systemd/`, documented in `docs/deployment.md`):

```ini
# risk-worker.service
[Service]
ExecStart=%h/risk/.venv/bin/python -m risk_engine.cli.worker
EnvironmentFile=%h/risk/.env
Restart=on-failure
[Install]
WantedBy=default.target
```

```ini
# risk-ui.service
[Service]
ExecStart=%h/risk/.venv/bin/streamlit run %h/risk/src/risk_engine/ui/app.py --server.address=127.0.0.1
EnvironmentFile=%h/risk/.env
Restart=on-failure
[Install]
WantedBy=default.target
```

```ini
# risk-daily.service
[Service]
Type=oneshot
ExecStart=%h/risk/.venv/bin/python -m risk_engine.cli.enqueue --trigger schedule
EnvironmentFile=%h/risk/.env
```

```ini
# risk-daily.timer
[Timer]
OnCalendar=*-*-* 20:00:00 Asia/Kolkata
Persistent=true
[Install]
WantedBy=timers.target
```

These are design outlines, not tested unit files. Enable user lingering if services must run without an interactive login. A sleeping/off laptop cannot execute the timer; use an always-on host if that becomes a requirement.

## 14. Logging, monitoring, backup and uploads

- JSON-lines logs: timestamp, run_id, step, attempt, event, duration and error code. Rotate; never log secrets or holdings.
- Metrics: stage durations, rows read/written, source errors, findings by rule, peak memory and disk.
- Backups: pause worker between runs; SQLite backup API; copy all referenced raw data, manifests and published snapshots; checksum-verify restore.
- Uploads: size limits, archive expansion limits, content/schema validation, generated storage names.
- Never delete data required to reproduce a publication.

## 15. Test strategy

| Level | Required proof |
|---|---|
| Unit | Each formula against hand-worked/independent values |
| Property | Row order invariant; weights sum to 1; future data cannot alter past forecast |
| Source contract | Saved sample files parse; schema changes are rejected |
| Data trial | Splits, bonuses, dividends, new listings and symbol changes against independent references |
| Pipeline | Same inputs yield same results within tolerance; reruns create no duplicate publications |
| Finding persistence | Unresolved jump remains held on next run |
| Failure | Kill worker at each publish step; disk full; partial/revised source data |
| Concurrency | Duplicate clicks, cancel during publish, holdings edit during run, rollback during run |
| Performance | Proposed targets at 500 stocks and measurements at 2,000 |
| Restore | Backup reopens and reproduces a published result |

## 16. First coding milestones

1. Source/bhavcopy data trial; document adjustment semantics, source terms, coverage and failure behaviour.
2. Domain types, SQLite migrations, data paths and manifests.
3. Source adapters plus saved fixtures.
4. Quality rules, source comparisons and persistent review decisions.
5. Risk calculations adapted from prototype and independently tested.
6. Runner, idempotency, atomic publication, rollback and failure tests.
7. Services, Streamlit UI, systemd deployment, backups and benchmarks.

Do not start by expanding models or adding distributed tools. Prove the data contract and reproducibility first.
