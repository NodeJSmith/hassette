"""Smoke test for scheduled_jobs schema in 001.sql.

Migration 002 (trigger_label/trigger_detail/trigger_type CHECK) is now part of
the initial 001.sql schema. These tests verify the corresponding schema behaviour.
"""

import sqlite3
from pathlib import Path

import pytest

from tests.support.sql import insert_job_row, sqlite_conn, table_columns


class TestScheduledJobsSchema:
    def test_migration_creates_trigger_columns(self, migrated_db_path: Path) -> None:
        """001.sql includes trigger_label and trigger_detail columns in scheduled_jobs."""
        with sqlite_conn(migrated_db_path) as conn:
            columns = table_columns(conn, "scheduled_jobs")
            assert "trigger_label" in columns, "trigger_label column missing from scheduled_jobs"
            assert "trigger_detail" in columns, "trigger_detail column missing from scheduled_jobs"

    def test_insert_with_known_trigger_type_succeeds(self, migrated_db_path: Path) -> None:
        """INSERT with a known trigger_type value must succeed."""
        with sqlite_conn(migrated_db_path) as conn:
            insert_job_row(
                conn,
                handler_method="my_app.MyApp.my_handler",
                trigger_type="once",
                trigger_label="once",
            )
            conn.commit()

            cursor = conn.execute("SELECT trigger_label, trigger_detail FROM scheduled_jobs WHERE job_name = 'my_job'")
            row = cursor.fetchone()
            assert row is not None
            assert row[0] == "once"
            assert row[1] is None

    def test_rejects_unknown_trigger_type(self, migrated_db_path: Path) -> None:
        """CHECK constraint on trigger_type rejects unknown values."""
        with sqlite_conn(migrated_db_path) as conn, pytest.raises(sqlite3.IntegrityError):
            insert_job_row(
                conn,
                handler_method="my_app.MyApp.my_handler",
                trigger_type="unknown_type",
                trigger_label="",
            )

    def test_trigger_label_defaults_to_empty_string(self, migrated_db_path: Path) -> None:
        """trigger_label defaults to empty string when not supplied explicitly."""
        with sqlite_conn(migrated_db_path) as conn:
            insert_job_row(conn, job_name="default_job", handler_method="my_app.MyApp.my_handler")
            conn.commit()

            cursor = conn.execute("SELECT trigger_label FROM scheduled_jobs WHERE job_name = 'default_job'")
            row = cursor.fetchone()
            assert row is not None
            assert row[0] == ""
