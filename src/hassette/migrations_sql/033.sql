-- Migration 033: api_write_targets — one row per id an api_writes row's target names, so recorded calls
-- can be read by device. Reading them out of api_writes.target instead means parsing the JSON of every row in
-- the time range, which takes seconds on a large database.
--
-- Kept in step by triggers, so every insert into and delete from api_writes (recorder, retention, size failsafe)
-- is covered without code of its own. api_writes.target and sent_ts never change after the insert. helper_id is
-- left out: it names a helper's definition, not a device.
--
-- target_kind is the target key without its "_id" (substr below). The keys are api/writes.py's
-- SERVICE_TARGET_KEYS; a new one needs a migration that recreates these triggers.
CREATE TABLE api_write_targets (
    target_kind TEXT NOT NULL,
    target_id   TEXT NOT NULL,
    sent_ts     REAL NOT NULL,
    write_rowid INTEGER NOT NULL,
    PRIMARY KEY (target_kind, target_id, sent_ts, write_rowid)
) WITHOUT ROWID;

CREATE TRIGGER trg_aw_targets_insert AFTER INSERT ON api_writes WHEN NEW.target IS NOT NULL
BEGIN
    INSERT OR IGNORE INTO api_write_targets (target_kind, target_id, sent_ts, write_rowid)
    SELECT substr(k.key, 1, length(k.key) - 3), v.value, NEW.sent_ts, NEW.id
    FROM json_each(NEW.target) k, json_each(k.value) v
    WHERE k.key IN ('entity_id', 'device_id', 'area_id', 'floor_id', 'label_id');
END;

-- Deletes by primary key, from the deleted row's own target, so the table needs no second index.
CREATE TRIGGER trg_aw_targets_delete AFTER DELETE ON api_writes WHEN OLD.target IS NOT NULL
BEGIN
    DELETE FROM api_write_targets
    WHERE (target_kind, target_id, sent_ts, write_rowid) IN (
        SELECT substr(k.key, 1, length(k.key) - 3), v.value, OLD.sent_ts, OLD.id
        FROM json_each(OLD.target) k, json_each(k.value) v
    );
END;

INSERT OR IGNORE INTO api_write_targets (target_kind, target_id, sent_ts, write_rowid)
SELECT substr(k.key, 1, length(k.key) - 3), v.value, w.sent_ts, w.id
FROM api_writes w, json_each(w.target) k, json_each(k.value) v
WHERE w.target IS NOT NULL AND k.key IN ('entity_id', 'device_id', 'area_id', 'floor_id', 'label_id');
