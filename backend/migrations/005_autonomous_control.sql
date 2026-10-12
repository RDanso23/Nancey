-- Persist paper schedule, operator hold, recovery latch and statistical policy.
CREATE TABLE IF NOT EXISTS autonomous_control (
    id VARCHAR(80) PRIMARY KEY,
    payload JSON NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
