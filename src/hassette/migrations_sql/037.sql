-- Migration 037: counter_slices — what Hassette counted about itself (losses, failures, sampling), over time.
--
-- One row per session, pipeline counter and 5-minute slice in which the counter went up
-- (hassette/pipeline_counters.py). A counter that didn't go up has no row. The upsert adds count and widens
-- first_ts/last_ts, so a slice saved in several steps stays one row. counter is the PipelineCounter member
-- name in lower case.
CREATE TABLE counter_slices (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   INTEGER NOT NULL REFERENCES sessions(id),
    counter      TEXT NOT NULL,
    slice_start  REAL NOT NULL,
    count        INTEGER NOT NULL,
    first_ts     REAL NOT NULL,
    last_ts      REAL NOT NULL
);

CREATE UNIQUE INDEX idx_cs_key     ON counter_slices(session_id, counter, slice_start);
CREATE INDEX idx_cs_last_ts        ON counter_slices(last_ts);
