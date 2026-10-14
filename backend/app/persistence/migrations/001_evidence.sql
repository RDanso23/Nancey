-- Dedicated phase-14 stores only; never apply to the Paper/Live account database.
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    updated_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    sequence INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    scope TEXT,
    event_id TEXT UNIQUE NOT NULL,
    received_at TEXT NOT NULL,
    monotonic_ns INTEGER NOT NULL,
    process_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    previous_sha256 TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    authentication TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_decisions (
    run_id TEXT NOT NULL,
    tick INTEGER NOT NULL,
    payload TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    PRIMARY KEY(run_id, tick)
);
CREATE INDEX IF NOT EXISTS event_scope ON events(scope, sequence);
CREATE INDEX IF NOT EXISTS event_kind ON events(kind, sequence);
CREATE TRIGGER IF NOT EXISTS event_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'Evidence is append-only'); END;
CREATE TRIGGER IF NOT EXISTS event_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'Evidence is append-only'); END;
PRAGMA user_version=1;
