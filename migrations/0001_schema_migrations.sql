-- Records which migrations have been applied. The migration runner creates this
-- table itself before reading it; keeping the statement here makes the first
-- migration explicit and safe to re-run.
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    checksum TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
