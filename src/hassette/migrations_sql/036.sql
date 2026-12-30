-- Migration 036: lifecycle_events records framework services failing and recovering (kind 'service').
--
-- SQLite can't change a CHECK constraint, so the table is rebuilt under the same name with every row and id kept.
-- The columns are 026.sql's; a service row carries neither app_key nor instance_name, and names the service in
-- details.
CREATE TABLE lifecycle_events_new (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id     INTEGER NOT NULL REFERENCES sessions(id),
    kind           TEXT NOT NULL CHECK (kind IN ('app', 'connection', 'block', 'service')),
    app_key        TEXT,
    instance_name  TEXT,
    from_status    TEXT,
    to_status      TEXT NOT NULL,
    details        TEXT NOT NULL,
    ts             REAL NOT NULL
);

INSERT INTO lifecycle_events_new
    (id, session_id, kind, app_key, instance_name, from_status, to_status, details, ts)
SELECT id, session_id, kind, app_key, instance_name, from_status, to_status, details, ts FROM lifecycle_events;

DROP TABLE lifecycle_events;
ALTER TABLE lifecycle_events_new RENAME TO lifecycle_events;

CREATE INDEX idx_le_ts      ON lifecycle_events(ts);
CREATE INDEX idx_le_app_ts  ON lifecycle_events(app_key, ts);
CREATE INDEX idx_le_session ON lifecycle_events(session_id);
