-- Control database, version 1. Technical design section 4 is the contract;
-- columns and tables marked (+) are additions needed to implement it.

CREATE TABLE instruments (
  instrument_id INTEGER PRIMARY KEY,
  canonical_symbol TEXT NOT NULL UNIQUE,                -- (+) NSE symbol, e.g. INFY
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
  created_at TEXT NOT NULL,
  requested_by TEXT,                                    -- (+)
  parent_run_id TEXT,                                   -- (+) retry/recovery lineage
  started_at TEXT,                                      -- (+)
  finished_at TEXT,                                     -- (+)
  error_code TEXT,                                      -- (+)
  error_message TEXT                                    -- (+)
);
CREATE UNIQUE INDEX one_queued ON runs(dedupe_key) WHERE state='queued';
CREATE UNIQUE INDEX one_running ON runs(state) WHERE state='running';
CREATE INDEX runs_state_created ON runs(state, created_at);

CREATE TABLE run_steps (
  run_id TEXT REFERENCES runs,
  step TEXT,
  attempt INTEGER,
  state TEXT,
  input_hash TEXT,
  output_ref TEXT,
  output_hash TEXT,                                     -- (+) checksum of stage output files
  error_code TEXT,
  started_at TEXT,
  ended_at TEXT,
  reused INTEGER NOT NULL DEFAULT 0,                    -- (+)
  PRIMARY KEY (run_id, step, attempt)
);
CREATE INDEX run_steps_reuse ON run_steps(step, input_hash, state);

CREATE TABLE portfolio_outcomes (
  run_id TEXT REFERENCES runs,
  portfolio_id INTEGER REFERENCES portfolios,
  holdings_version INTEGER NOT NULL,
  state TEXT NOT NULL CHECK (
    state IN ('passed','awaiting_review','blocked','published','rejected','superseded')
  ),
  detail_json TEXT,                                     -- (+) reasons, finding fingerprints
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
CREATE INDEX findings_fp ON quality_findings(fingerprint);
CREATE INDEX findings_run ON quality_findings(run_id);

CREATE TABLE finding_decisions (
  decision_id INTEGER PRIMARY KEY,
  fingerprint TEXT NOT NULL,
  decision TEXT CHECK (decision IN ('accept','reject')),
  reason TEXT NOT NULL,
  actor TEXT NOT NULL,
  decided_at TEXT NOT NULL
);
CREATE INDEX decisions_fp ON finding_decisions(fingerprint, decision_id);

CREATE TABLE publications (
  publication_id INTEGER PRIMARY KEY,
  portfolio_id INTEGER NOT NULL,
  run_id TEXT NOT NULL,
  action TEXT NOT NULL,                                 -- auto | approved | rollback
  published_at TEXT NOT NULL,
  actor TEXT,                                           -- (+)
  note TEXT                                             -- (+)
);
CREATE INDEX publications_portfolio ON publications(portfolio_id, publication_id);

CREATE TABLE current_publication (
  portfolio_id INTEGER PRIMARY KEY,
  publication_id INTEGER NOT NULL REFERENCES publications
);

-- (+) every trigger, override, decision and setting change
CREATE TABLE audit_events (
  event_id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  subject TEXT,
  detail_json TEXT
);
CREATE INDEX audit_ts ON audit_events(ts);

-- (+) data versions; the accepted baseline pointer lives in meta
CREATE TABLE data_versions (
  data_version TEXT PRIMARY KEY,
  parent TEXT,
  run_id TEXT,
  mode TEXT,
  accepted INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);

CREATE TABLE meta (
  key TEXT PRIMARY KEY,
  value TEXT
);

-- (+) user-confirmed non-session weekdays (market-wide holidays)
CREATE TABLE calendar_overrides (
  trade_date TEXT PRIMARY KEY,
  is_session INTEGER NOT NULL,
  reason TEXT NOT NULL,
  decided_at TEXT NOT NULL
);

-- (+) index of manually imported or fetched artifacts (evidence stays in raw/)
CREATE TABLE raw_artifacts (
  fetch_id TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  trade_date TEXT,
  checksum TEXT NOT NULL,
  imported_by TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX raw_artifacts_source ON raw_artifacts(source, trade_date);
