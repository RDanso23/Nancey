CREATE TABLE IF NOT EXISTS replay_sessions (
  id TEXT PRIMARY KEY,
  state TEXT DEFAULT 'stopped',
  replay_date TEXT NOT NULL,
  speed TEXT DEFAULT '1x',
  started_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
  stopped_at TIMESTAMPTZ,
  simulated_clock TIMESTAMPTZ,
  starting_equity NUMERIC DEFAULT 2000,
  ending_equity NUMERIC DEFAULT 2000,
  trades_today INTEGER DEFAULT 0,
  realized_pnl NUMERIC DEFAULT 0,
  payload JSONB DEFAULT '{}',
  updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS replay_trade_journal (
  id TEXT PRIMARY KEY,
  session_id TEXT,
  ticker TEXT NOT NULL,
  side TEXT NOT NULL,
  setup_type TEXT NOT NULL,
  decision TEXT NOT NULL,
  opportunity_score INTEGER DEFAULT 0,
  confidence INTEGER DEFAULT 0,
  high_conviction BOOLEAN DEFAULT FALSE,
  realized_pnl NUMERIC DEFAULT 0,
  pnl_pct NUMERIC DEFAULT 0,
  payload JSONB DEFAULT '{}',
  created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS replay_positions (
  id TEXT PRIMARY KEY,
  session_id TEXT,
  journal_id TEXT NOT NULL,
  symbol TEXT NOT NULL,
  qty NUMERIC NOT NULL,
  entry_price NUMERIC NOT NULL,
  current_price NUMERIC NOT NULL,
  stop_price NUMERIC NOT NULL,
  target_price NUMERIC NOT NULL,
  status TEXT DEFAULT 'open',
  high_conviction BOOLEAN DEFAULT FALSE,
  payload JSONB DEFAULT '{}',
  opened_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
  closed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS replay_equity_curve (
  id BIGSERIAL PRIMARY KEY,
  session_id TEXT,
  equity NUMERIC NOT NULL,
  realized_pnl NUMERIC DEFAULT 0,
  unrealized_pnl NUMERIC DEFAULT 0,
  created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS replay_reports (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  payload JSONB DEFAULT '{}',
  created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_replay_sessions_replay_date ON replay_sessions(replay_date);
CREATE INDEX IF NOT EXISTS ix_replay_trade_journal_session_id ON replay_trade_journal(session_id);
CREATE INDEX IF NOT EXISTS ix_replay_trade_journal_ticker ON replay_trade_journal(ticker);
CREATE INDEX IF NOT EXISTS ix_replay_positions_session_id ON replay_positions(session_id);
CREATE INDEX IF NOT EXISTS ix_replay_equity_curve_session_id ON replay_equity_curve(session_id);
CREATE INDEX IF NOT EXISTS ix_replay_reports_session_id ON replay_reports(session_id);
