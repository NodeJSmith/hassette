-- Migration 032: drop listeners.priority. Nothing sets or reads it: StateProxy writes the cache inline before
-- dispatch, not through a high-priority listener. No index, view or trigger names the column, so the drop only
-- rewrites the table.
--
-- One-way: rolling back past 032 means deleting the telemetry database.
ALTER TABLE listeners DROP COLUMN priority;
