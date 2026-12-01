-- Migration 031: integration_entities leaves hassette.db (spec 164).
--
-- App-declared entities and their values now live in hassette-state.db, owned state that is never deleted to
-- recover from a bad telemetry database. Existing values are not copied: apps set their switch and sensor values
-- again at the first start after this migration.
DROP TABLE IF EXISTS integration_entities;
