-- Migration 040: lifecycle_events records what the size limit removed (kind 'cleanup').
--
-- The table is rebuilt to widen the CHECK, as in 036.sql, with every row and id kept. A cleanup row carries neither
-- app_key nor instance_name. Its details say how far back it reached (CleanupDetails in
-- core/database/telemetry/lifecycle_rows.py).
CREATE TABLE lifecycle_events_new (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id     INTEGER NOT NULL REFERENCES sessions(id),
    kind           TEXT NOT NULL CHECK (kind IN ('app', 'connection', 'block', 'service', 'cleanup')),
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
-- Every timeline page asks for the furthest cleanup.
CREATE INDEX idx_le_cleanup ON lifecycle_events(ts) WHERE kind = 'cleanup';
