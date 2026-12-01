"""The stored record format of ``hassette-state.db`` is pinned to ``SUPPORTED_STATE_VERSION`` (spec 164 D5).

An older Hassette rolled back onto a newer file reads it leniently: a field it doesn't know is ignored, and a value
it can't decode resets to the default with a WARNING, which the instance's next commit then writes over the stored
value. So a change to how a record or a value is stored must bump ``SUPPORTED_STATE_VERSION`` (making older code
refuse the file) unless older code still reads it correctly. These tests fail on any such change, so whoever makes it
decides on the bump and updates them, instead of the rule living only in a comment.
"""

import json

from whenever import Date, Instant

from hassette.core.integration_store import SCHEMA_DDL, SUPPORTED_STATE_VERSION, encode_document, encode_record
from hassette.integration.declarations import Declaration, EntityState, IntegrationPlatform, encode_value

FROZEN_VERSION = 1
"""The version the frozen format below belongs to. Bump it together with ``SUPPORTED_STATE_VERSION``."""

FROZEN_RECORD_KEYS = {
    "key",
    "platform",
    "name",
    "default_entity_id",
    "entity_category",
    "icon",
    "initial",
    "unit",
    "device_class",
    "state_class",
    "options",
    "value",
    "attributes",
}


def test_the_supported_version_is_the_one_the_format_is_frozen_at() -> None:
    assert SUPPORTED_STATE_VERSION == FROZEN_VERSION


def test_a_record_holds_exactly_the_frozen_fields() -> None:
    declaration = Declaration(key="temp", platform=IntegrationPlatform.SENSOR, name="Temp", unit="°C")
    record = encode_record(declaration, EntityState(21.5, {"a": 1}))

    assert set(record) == FROZEN_RECORD_KEYS
    assert (record["platform"], record["value"], record["attributes"]) == ("sensor", "21.5", {"a": 1})


def test_the_table_and_document_shape_are_frozen() -> None:
    assert SCHEMA_DDL == (
        "CREATE TABLE IF NOT EXISTS entities ("
        "app_key TEXT NOT NULL, instance_name TEXT NOT NULL, doc TEXT NOT NULL, PRIMARY KEY (app_key, instance_name))"
    )
    declaration = Declaration(key="show", platform=IntegrationPlatform.SWITCH, name="Show", initial=False)
    state = EntityState(True, {"nested": {"list": [1, "a", None]}, "flag": False})
    document = json.loads(encode_document([(declaration, state)]))
    assert list(document) == ["entities"]
    [record] = document["entities"]
    assert record == encode_record(declaration, state)
    assert record["attributes"] == {"nested": {"list": [1, "a", None]}, "flag": False}


def test_platform_names_are_frozen() -> None:
    assert {str(platform) for platform in IntegrationPlatform} == {"button", "switch", "sensor", "binary_sensor"}


def test_value_encodings_are_frozen() -> None:
    assert [
        encode_value(value)
        for value in (None, True, 3, 2.5, "on", Instant.from_utc(2026, 1, 2, 3, 4, 5), Date(2026, 1, 2))
    ] == [None, "true", "3", "2.5", '"on"', '"2026-01-02T03:04:05Z"', '"2026-01-02"']
