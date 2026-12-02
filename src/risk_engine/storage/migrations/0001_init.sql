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
CREATE TABLE trading_calendar (
  exchange TEXT NOT NULL,
  trade_date TEXT NOT NULL,
  session_type TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (exchange, trade_date)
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
  error TEXT,
  created_at TEXT NOT NULL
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
CREATE INDEX findings_fingerprint ON quality_findings(fingerprint);
CREATE TABLE finding_decisions (
  decision_id INTEGER PRIMARY KEY,
  fingerprint TEXT NOT NULL,
  decision TEXT CHECK (decision IN ('accept','reject')),
  reason TEXT NOT NULL,
  actor TEXT NOT NULL,
  decided_at TEXT NOT NULL
);
CREATE INDEX decisions_fingerprint ON finding_decisions(fingerprint);
CREATE TABLE publications (
  publication_id INTEGER PRIMARY KEY,
  portfolio_id INTEGER NOT NULL,
  run_id TEXT NOT NULL,
  action TEXT NOT NULL,
  published_at TEXT NOT NULL
);
CREATE INDEX publications_portfolio ON publications(portfolio_id, publication_id);
CREATE TABLE current_publication (
  portfolio_id INTEGER PRIMARY KEY,
  publication_id INTEGER NOT NULL REFERENCES publications
);
CREATE TABLE audit_log (
  event_id INTEGER PRIMARY KEY,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  subject TEXT,
  before_json TEXT,
  after_json TEXT,
  reason TEXT,
  at TEXT NOT NULL
);
