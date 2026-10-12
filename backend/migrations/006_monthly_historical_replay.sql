-- Monthly historical accounts, journals and reports never touch paper/replay/live tables.
CREATE TABLE IF NOT EXISTS monthly_replay_runs (
    id VARCHAR(80) PRIMARY KEY,
    state VARCHAR(32) NOT NULL,
    payload JSON NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
