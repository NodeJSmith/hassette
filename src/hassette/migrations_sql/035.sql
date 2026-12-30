-- Migration 035: what App Detail reads about refused calls and listener filters.
--
-- listeners.filters is a JSON array of one summary per caller filter. Rows from before it read '[]' until their
-- listener is registered again, which every start does.
ALTER TABLE listeners ADD COLUMN filters TEXT NOT NULL DEFAULT '[]';

-- Refused calls are few; this finds them without reading every call. A query uses it only if its WHERE repeats
-- the outcome list, as literals (SQL_REFUSED_OUTCOMES).
CREATE INDEX idx_aw_refused ON api_writes(sent_ts, execution_id)
    WHERE outcome IN ('rejected', 'connection_lost', 'unresolved', 'not_sent');
