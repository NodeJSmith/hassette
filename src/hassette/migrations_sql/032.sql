-- Migration 032: drop listeners.priority.
--
-- Listener priority existed so StateProxy's cache write could run before app handlers. It never did that (priority
-- only ordered listeners within one route), and StateProxy now writes the cache inline before dispatch, so nothing
-- sets or reads priority. No index, view or trigger names the column, so the drop only rewrites the table.
--
-- One-way: rolling back past 032 means deleting the telemetry database.
ALTER TABLE listeners DROP COLUMN priority;
