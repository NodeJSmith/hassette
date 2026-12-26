"""Unit tests for TelemetryRepository rows keyed by instance name: upserts and per-instance reconciliation."""

import aiosqlite
import pytest

from hassette.core.database.telemetry.insert_params import stored_instance_name
from hassette.core.database.telemetry.repository import TelemetryRepository
from hassette.types.types import FRAMEWORK_APP_KEY
from tests.support.factories import DEFAULT_TEST_APP_KEY, make_job_registration, make_listener_registration
from tests.support.registration_rows import register_job_row, register_listener_row

from .conftest import assert_job_count, fetch_job_field, fetch_listener_field

FRAMEWORK_KEY = f"{FRAMEWORK_APP_KEY}.BusService"


async def test_listener_reorder_keeps_the_row(telemetry_repo: TelemetryRepository) -> None:
    """Moving a config block doesn't change the identity, so history stays with the instance."""
    first = await register_listener_row(telemetry_repo, make_listener_registration(instance_name="upstairs"))
    second = await register_listener_row(telemetry_repo, make_listener_registration(instance_name="upstairs"))

    assert second == first


async def test_job_reorder_keeps_the_row(telemetry_repo: TelemetryRepository) -> None:
    first = await register_job_row(telemetry_repo, make_job_registration(instance_name="upstairs"))
    second = await register_job_row(telemetry_repo, make_job_registration(instance_name="upstairs"))

    assert second == first


async def test_two_instance_names_do_not_share_a_row(telemetry_repo: TelemetryRepository) -> None:
    """The name is the identity: otherwise identical registrations under two names are two rows."""
    upstairs = await register_listener_row(telemetry_repo, make_listener_registration(instance_name="upstairs"))
    downstairs = await register_listener_row(telemetry_repo, make_listener_registration(instance_name="downstairs"))

    assert upstairs != downstairs


async def test_rename_starts_a_new_row_and_renaming_back_restores_the_old_one(
    telemetry_repo: TelemetryRepository, telemetry_db: aiosqlite.Connection
) -> None:
    original = await register_listener_row(telemetry_repo, make_listener_registration(instance_name="upstairs"))
    renamed = await register_listener_row(telemetry_repo, make_listener_registration(instance_name="attic"))
    await telemetry_db.execute("UPDATE listeners SET retired_at = 1.0 WHERE id = ?", (original,))
    await telemetry_db.commit()

    restored = await register_listener_row(telemetry_repo, make_listener_registration(instance_name="upstairs"))

    assert renamed != original
    assert restored == original
    assert await fetch_listener_field(telemetry_db, original, "retired_at") is None


async def test_framework_listener_reregistration_does_not_duplicate(
    telemetry_repo: TelemetryRepository, telemetry_db: aiosqlite.Connection
) -> None:
    """Without a stored name, SQLite's distinct NULLs would insert a duplicate row on every restart."""
    registration = make_listener_registration(app_key=FRAMEWORK_KEY, instance_name=None, source_tier="framework")

    first = await register_listener_row(telemetry_repo, registration)
    second = await register_listener_row(telemetry_repo, registration)

    assert second == first
    assert await fetch_listener_field(telemetry_db, first, "instance_name") == FRAMEWORK_APP_KEY


async def test_framework_job_reregistration_does_not_duplicate(
    telemetry_repo: TelemetryRepository, telemetry_db: aiosqlite.Connection
) -> None:
    registration = make_job_registration(app_key=FRAMEWORK_KEY, instance_name=None, source_tier="framework")

    first = await register_job_row(telemetry_repo, registration)
    second = await register_job_row(telemetry_repo, registration)

    assert second == first
    assert await fetch_job_field(telemetry_db, first, "instance_name") == FRAMEWORK_APP_KEY


async def test_app_tier_registration_without_a_name_raises(telemetry_repo: TelemetryRepository) -> None:
    with pytest.raises(ValueError, match=DEFAULT_TEST_APP_KEY):
        await register_listener_row(telemetry_repo, make_listener_registration(instance_name=None))
    with pytest.raises(ValueError, match=DEFAULT_TEST_APP_KEY):
        await register_job_row(telemetry_repo, make_job_registration(instance_name=None))


@pytest.mark.parametrize(
    ("instance_name", "source_tier", "expected"),
    [
        ("upstairs", "app", "upstairs"),
        (None, "framework", FRAMEWORK_APP_KEY),
        ("ignored", "framework", FRAMEWORK_APP_KEY),
    ],
)
def test_stored_instance_name(instance_name: str | None, source_tier, expected: str) -> None:
    assert stored_instance_name("my_app", instance_name, source_tier) == expected


@pytest.mark.parametrize("instance_name", [None, ""])
def test_stored_instance_name_refuses_an_unnamed_app(instance_name: str | None) -> None:
    with pytest.raises(ValueError, match="my_app"):
        stored_instance_name("my_app", instance_name, "app")


async def test_reconcile_scoped_to_a_name_leaves_sibling_rows_alone(
    telemetry_repo: TelemetryRepository, telemetry_db: aiosqlite.Connection
) -> None:
    """Restarting one instance must not retire or delete another's rows, wherever either sits in config."""
    stale = await register_listener_row(
        telemetry_repo, make_listener_registration(instance_name="upstairs", name="stale")
    )
    sibling = await register_listener_row(
        telemetry_repo, make_listener_registration(instance_name="downstairs", name="stale")
    )
    stale_job = await register_job_row(telemetry_repo, make_job_registration(instance_name="upstairs"))
    sibling_job = await register_job_row(telemetry_repo, make_job_registration(instance_name="downstairs"))

    await telemetry_repo.reconcile_registrations(DEFAULT_TEST_APP_KEY, [], [], instance_name="upstairs")

    assert await fetch_listener_field(telemetry_db, stale, "retired_at") is not None, (
        "The reconciled instance's stale listener should be retired"
    )
    assert await fetch_listener_field(telemetry_db, sibling, "retired_at") is None, (
        "A sibling at the same index should be untouched"
    )
    await assert_job_count(telemetry_db, stale_job, 0, "The reconciled instance's stale job should be deleted")
    await assert_job_count(telemetry_db, sibling_job, 1, "A sibling job at the same index should be untouched")
