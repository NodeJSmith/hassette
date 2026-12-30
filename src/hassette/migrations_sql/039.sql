-- Migration 039: log_records.stack — the call stack a line was logged with, apart from its message.
-- NULL for lines without one. Rows stored before this migration keep their stack at the end of message.
ALTER TABLE log_records ADD COLUMN stack TEXT;
PRAGMA user_version = 39;
