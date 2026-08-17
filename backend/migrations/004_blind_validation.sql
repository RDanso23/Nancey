CREATE TABLE IF NOT EXISTS validation_configs (
  id TEXT PRIMARY KEY,
  payload JSONB DEFAULT '{}',
  created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS validation_runs (
  id TEXT PRIMARY KEY,
  run_number INTEGER NOT NULL,
  mode TEXT NOT NULL,
  partition TEXT NOT NULL,
  status TEXT NOT NULL,
  validation_config_id TEXT NOT NULL,
  start_date TEXT NOT NULL,
  end_date TEXT NOT NULL,
  official BOOLEAN DEFAULT FALSE,
  payload JSONB DEFAULT '{}',
  created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS walk_forward_runs (
  id TEXT PRIMARY KEY,
  validation_config_id TEXT NOT NULL,
  status TEXT NOT NULL,
  payload JSONB DEFAULT '{}',
  created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS market_data_comparison_runs (
  id TEXT PRIMARY KEY,
  validation_config_id TEXT NOT NULL,
  conclusion TEXT NOT NULL,
  payload JSONB DEFAULT '{}',
  created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS paper_validation_runs (
  id TEXT PRIMARY KEY,
  validation_config_id TEXT NOT NULL,
  paper_session_id TEXT,
  status TEXT DEFAULT 'TESTING',
  payload JSONB DEFAULT '{}',
  created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_validation_runs_number ON validation_runs(run_number);
CREATE INDEX IF NOT EXISTS ix_validation_runs_mode ON validation_runs(mode);
CREATE INDEX IF NOT EXISTS ix_validation_runs_partition ON validation_runs(partition);
CREATE INDEX IF NOT EXISTS ix_validation_runs_status ON validation_runs(status);
CREATE INDEX IF NOT EXISTS ix_validation_runs_config ON validation_runs(validation_config_id);
CREATE INDEX IF NOT EXISTS ix_validation_runs_dates ON validation_runs(start_date, end_date);
CREATE INDEX IF NOT EXISTS ix_walk_forward_runs_config ON walk_forward_runs(validation_config_id);
CREATE INDEX IF NOT EXISTS ix_market_data_comparison_runs_config ON market_data_comparison_runs(validation_config_id);
CREATE INDEX IF NOT EXISTS ix_paper_validation_runs_config ON paper_validation_runs(validation_config_id);
CREATE INDEX IF NOT EXISTS ix_paper_validation_runs_session ON paper_validation_runs(paper_session_id);
