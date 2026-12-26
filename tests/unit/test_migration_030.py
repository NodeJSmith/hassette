"""Tests for migration 030: integration_entities.platform's CHECK adds binary_sensor."""

import sqlite3
from pathlib import Path

import pytest

from hassette.core.database.migration_runner import run_migrations
from tests.support.sql import sqlite_conn

ROW_COLUMNS = "app_key, instance_name, key, platform, name, value, attributes, entity_category, icon"


def test_rows_survive_and_binary_sensor_rows_fit(tmp_path: Path) -> None:
    """A 029 row keeps every field at 030; binary_sensor, rejected at 029, now inserts; other platforms don't."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path, target=29)
    stored = ("my_app", "kitchen", "temp", "sensor", "Temp", "21.5", '{"a": 1}', "diagnostic", "mdi:cat")
    with sqlite_conn(db_path) as conn:
        conn.execute(f"INSERT INTO integration_entities ({ROW_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", stored)
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute(
                "INSERT INTO integration_entities (app_key, instance_name, key, platform, name) "
                "VALUES ('my_app', 'kitchen', 'home', 'binary_sensor', 'Home')"
            )

    run_migrations(db_path, target=30)

    with sqlite_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO integration_entities (app_key, instance_name, key, platform, name, value) "
            "VALUES ('my_app', 'kitchen', 'home', 'binary_sensor', 'Home', 'true')"
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute(
                "INSERT INTO integration_entities (app_key, instance_name, key, platform, name) "
                "VALUES ('my_app', 'kitchen', 'lamp', 'light', 'Lamp')"
            )
        rows = conn.execute(f"SELECT {ROW_COLUMNS} FROM integration_entities ORDER BY key").fetchall()

    assert rows == [
        ("my_app", "kitchen", "home", "binary_sensor", "Home", "true", None, None, None),
        stored,
    ]
