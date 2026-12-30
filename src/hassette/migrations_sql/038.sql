-- Migration 038: log_records.file_name — the source file's name (no directory) a line was logged from, beside lineno.
-- NULL for rows stored before this migration.
ALTER TABLE log_records ADD COLUMN file_name TEXT;
PRAGMA user_version = 38;
