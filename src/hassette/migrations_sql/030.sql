-- Migration 030: integration_entities.platform's CHECK adds 'binary_sensor'.
--
-- The CHECK lists exactly the wire vocabulary IntegrationPlatformName (tests/unit/core/test_wire_check_parity.py).
-- SQLite can't alter a CHECK in place, so the table is rebuilt: create it with the widened CHECK, copy every row,
-- drop the old table and rename the new one into place. No index, view, trigger or foreign key refers to
-- integration_entities, so nothing else needs recreating. Column order matches the old table plus 028/029's
-- appended columns.
CREATE TABLE integration_entities_new (
    app_key            TEXT NOT NULL,
    instance_name      TEXT NOT NULL,
    key                TEXT NOT NULL,
    platform           TEXT NOT NULL CHECK (platform IN ('button', 'switch', 'sensor', 'binary_sensor')),
    name               TEXT NOT NULL,
    default_entity_id  TEXT,
    initial            INTEGER,
    unit               TEXT,
    device_class       TEXT,
    state_class        TEXT,
    options            TEXT,
    value              TEXT,
    attributes         TEXT,
    entity_category    TEXT,
    icon               TEXT,
    PRIMARY KEY (app_key, instance_name, key, platform)
);

INSERT INTO integration_entities_new (
    app_key, instance_name, key, platform, name, default_entity_id, initial,
    unit, device_class, state_class, options, value, attributes, entity_category, icon
)
SELECT app_key, instance_name, key, platform, name, default_entity_id, initial,
       unit, device_class, state_class, options, value, attributes, entity_category, icon
FROM integration_entities;

DROP TABLE integration_entities;

ALTER TABLE integration_entities_new RENAME TO integration_entities;
