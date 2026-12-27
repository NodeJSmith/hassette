import asyncio
import typing
from pathlib import Path
from unittest.mock import patch

import pytest

from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle.change_reconciler import PassWork
from hassette.core.app_lifecycle.registry import AppRegistry
from hassette.core.app_lifecycle.service import AppLifecycleService
from hassette.core.command_executor import CommandExecutor
from hassette.core.core import Hassette
from hassette.core.database.service import DatabaseService
from hassette.testing import HassetteHarness, make_test_config
from hassette.testing._harness_resources import HarnessHassette
from tests.support.app_manifests import make_test_app_manifest
from tests.support.app_pass_runner import serving_passes
from tests.support.factories import (
    make_job_registration,
    make_listener_registration,
)
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, noop
from tests.support.registration_rows import drain_db_writes


class TestRowsAcrossAPartialRestart:
    """What a restart of one instance does to the stored listener and job rows of that instance and its siblings.

    Uses a fresh ``AppLifecycleService`` + ``AppRegistry`` on its own harness, so the ``multi_instance`` manifest
    here never touches the shared ``hassette_with_app_handler`` registry that ``TestApps`` asserts app counts
    against.
    """

    MULTI_INSTANCE_APP_KEY = "multi_instance"

    def _make_manifest(self, app_config: list[dict]) -> AppManifest:
        return make_test_app_manifest(
            self.MULTI_INSTANCE_APP_KEY,
            "multi_instance_app.py",
            "MultiInstanceApp",
            app_config,
            display_name="Multi Instance",
        )

    @pytest.fixture
    async def real_db_lifecycle(
        self, tmp_path: Path
    ) -> typing.AsyncIterator[tuple[AppLifecycleService, CommandExecutor, DatabaseService]]:
        """A fresh ``AppLifecycleService`` on a harness whose database and command executor are the real ones.

        ``HassetteHarness`` builds database and command-executor doubles that persist nothing. Building this
        harness's root with the production factories for those two lets ``reconcile_app_registrations()`` run its
        real reconciliation SQL, which the DB-survival tests below need to observe.
        """
        with (
            patch.object(HarnessHassette, "_build_database_service", Hassette._build_database_service),
            patch.object(HarnessHassette, "_build_command_executor", Hassette._build_command_executor),
        ):
            harness = HassetteHarness(make_test_config(data_dir=tmp_path))
            await harness.start()
        try:
            hassette = harness.hassette
            lifecycle = AppLifecycleService(hassette, parent=None, registry=AppRegistry())
            try:
                async with serving_passes(lifecycle):
                    yield lifecycle, hassette.command_executor, hassette.database_service
            finally:
                await lifecycle.shutdown_all()
        finally:
            await harness.stop()

    async def apply_config(self, lifecycle: AppLifecycleService, app_config: list[dict]) -> None:
        """Change the multi-instance app's config and apply it the way a live config reload does."""
        lifecycle.registry.manifests[self.MULTI_INSTANCE_APP_KEY].app_config = app_config
        await lifecycle.run_pass(PassWork())

    @pytest.mark.parametrize(
        "new_config",
        [
            [{"value": "a", "instance_name": "alpha"}],
            [{"value": "a", "instance_name": "alpha"}, {"value": "b", "instance_name": "beta_renamed"}],
        ],
        ids=["removed", "renamed"],
    )
    async def test_a_name_leaving_the_config_stops_alone_and_its_rows_retire_at_the_reload(
        self,
        real_db_lifecycle: tuple[AppLifecycleService, CommandExecutor, DatabaseService],
        monkeypatch: pytest.MonkeyPatch,
        new_config: list[dict],
    ) -> None:
        """Its listener stops counting as active without waiting for a retention cycle, and is not deleted."""
        lifecycle, executor, db_service = real_db_lifecycle
        app_key = self.MULTI_INSTANCE_APP_KEY
        lifecycle.set_apps_configs(
            {
                app_key: self._make_manifest(
                    [{"value": "a", "instance_name": "alpha"}, {"value": "b", "instance_name": "beta"}]
                )
            }
        )
        await lifecycle.start_app(app_key)
        alpha = lifecycle.registry.get(app_key, "alpha")
        registered = {
            name: executor.register_listener(
                make_listener_registration(instance_name=name, app_key=app_key, name=f"{name}_l")
            )
            for name in ("alpha", "beta")
        }
        # This lifecycle's registry isn't the harness's, so the database reads this app's live set from it.
        monkeypatch.setattr(
            db_service,
            "live_instances",
            lambda: (
                [(app_key, config["instance_name"]) for config in new_config]
                + [(app_key, name) for name in lifecycle.registry.get_live_apps(app_key)]
            ),
        )

        await self.apply_config(lifecycle, new_config)

        assert lifecycle.registry.get(app_key, "alpha") is alpha, "the unchanged sibling keeps running"
        assert lifecycle.registry.get(app_key, "beta") is None

        async def retired_at(listener_id: int | None) -> float | None:
            cursor = await db_service.db.execute("SELECT retired_at FROM listeners WHERE id = ?", (listener_id,))
            row = await cursor.fetchone()
            assert row is not None, "retiring must keep the row, so a queued execution keeps its parent"
            return row["retired_at"]

        beta_retired_at = None
        for _ in range(200):
            beta_retired_at = await retired_at(registered["beta"])
            if beta_retired_at is not None:
                break
            await asyncio.sleep(0.01)
        assert beta_retired_at is not None
        assert await retired_at(registered["alpha"]) is None

    async def test_reload_instance_preserves_sibling_db_rows(
        self, real_db_lifecycle: tuple[AppLifecycleService, CommandExecutor, DatabaseService]
    ) -> None:
        """reload_instance() must not retire sibling instances' listener/job DB rows.

        MultiInstanceApp registers no listeners/jobs of its own, so both instances' rows are
        seeded directly via CommandExecutor to give the reconciliation SQL real rows to scope
        against. After reload_instance(app_key, "beta"), alpha's rows must survive unchanged
        while beta's stale rows (nothing "live" after its own reload) are retired or deleted —
        proving the reconciliation SQL is scoped by instance_name, not just app_key.
        """
        lifecycle, executor, db_service = real_db_lifecycle
        app_key = self.MULTI_INSTANCE_APP_KEY
        manifest = self._make_manifest(
            [{"value": "a", "instance_name": "alpha"}, {"value": "b", "instance_name": "beta"}]
        )
        lifecycle.set_apps_configs({app_key: manifest})

        await lifecycle.start_app(app_key)
        assert lifecycle.registry.get(app_key, "alpha") is not None, "Precondition: alpha should be running"
        assert lifecycle.registry.get(app_key, "beta") is not None, "Precondition: beta should be running"

        alpha_listener_id = executor.register_listener(
            make_listener_registration(
                instance_name="alpha",
                app_key=app_key,
                name="sibling_listener",
            )
        )
        alpha_job_id = executor.register_job(
            make_job_registration(
                instance_name="alpha",
                app_key=app_key,
                job_name="sibling_job",
            )
        )
        beta_listener_id = executor.register_listener(
            make_listener_registration(
                instance_name="beta",
                app_key=app_key,
                name="reloaded_listener",
            )
        )
        beta_job_id = executor.register_job(
            make_job_registration(
                instance_name="beta",
                app_key=app_key,
                job_name="reloaded_job",
            )
        )

        await lifecycle.reload_instance(app_key, "beta")

        alpha_listener_cursor = await db_service.db.execute(
            "SELECT id, retired_at FROM listeners WHERE id = ?", (alpha_listener_id,)
        )
        alpha_listener_row = await alpha_listener_cursor.fetchone()
        assert alpha_listener_row is not None, "sibling alpha's listener row must survive reload of beta"
        assert alpha_listener_row["retired_at"] is None, "sibling alpha's listener row must not be retired"

        alpha_job_cursor = await db_service.db.execute(
            "SELECT id, retired_at FROM scheduled_jobs WHERE id = ?", (alpha_job_id,)
        )
        alpha_job_row = await alpha_job_cursor.fetchone()
        assert alpha_job_row is not None, "sibling alpha's job row must survive reload of beta"
        assert alpha_job_row["retired_at"] is None, "sibling alpha's job row must not be retired"

        beta_listener_cursor = await db_service.db.execute(
            "SELECT retired_at FROM listeners WHERE id = ?", (beta_listener_id,)
        )
        beta_listener_row = await beta_listener_cursor.fetchone()
        assert beta_listener_row is not None, "beta's stale listener row should be retired, not deleted"
        assert beta_listener_row["retired_at"] is not None, "beta's stale listener row should be retired by its reload"

        beta_job_cursor = await db_service.db.execute("SELECT id FROM scheduled_jobs WHERE id = ?", (beta_job_id,))
        assert await beta_job_cursor.fetchone() is None, "beta's stale job row should be cleaned up by its own reload"

    async def test_registrations_made_while_reconcile_waits_for_the_database_stay_live(
        self,
        real_db_lifecycle: tuple[AppLifecycleService, CommandExecutor, DatabaseService],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A listener and job registered before the reconcile write is queued stay live, and so do later ones."""
        lifecycle, executor, db_service = real_db_lifecycle
        app_key = self.MULTI_INSTANCE_APP_KEY
        lifecycle.set_apps_configs({app_key: self._make_manifest([{"value": "a", "instance_name": "alpha"}])})
        await lifecycle.start_app(app_key)
        alpha = lifecycle.registry.get(app_key, "alpha")
        assert alpha is not None, "Precondition: alpha should be running"
        # No live listener backs this row, so its retirement shows that the reconcile write ran.
        stale_id = executor.register_listener(
            make_listener_registration(instance_name="alpha", app_key=app_key, name="stale_listener")
        )

        entered = asyncio.Event()
        gate = asyncio.Event()

        async def blocked_wait(*_args: object, **_kwargs: object) -> bool:
            entered.set()
            await gate.wait()
            return True

        monkeypatch.setattr(lifecycle.hassette, "wait_for_ready", blocked_wait)
        task = asyncio.ensure_future(lifecycle.reconcile_app_registrations(app_key, {"alpha": alpha}))
        await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

        during = alpha.bus.on(topic="test.reconcile_race", handler=noop, name="during_listener")
        during_job = alpha.scheduler.run_in(noop, 3600, name="during_job")
        gate.set()
        await task
        after = alpha.bus.on(topic="test.reconcile_race", handler=noop, name="after_listener")
        after_job = alpha.scheduler.run_in(noop, 3600, name="after_job")
        await drain_db_writes(db_service)

        cursor = await db_service.db.execute("SELECT id, retired_at FROM listeners WHERE app_key = ?", (app_key,))
        listener_retired_at = {row["id"]: row["retired_at"] for row in await cursor.fetchall()}
        assert listener_retired_at[stale_id] is not None, "the reconcile write must have run"
        live_retired_at = {row_id: retired for row_id, retired in listener_retired_at.items() if row_id != stale_id}
        assert live_retired_at == {during.listener.db_id: None, after.listener.db_id: None}

        cursor = await db_service.db.execute("SELECT id, retired_at FROM scheduled_jobs WHERE app_key = ?", (app_key,))
        job_retired_at = {row["id"]: row["retired_at"] for row in await cursor.fetchall()}
        assert job_retired_at == {during_job.db_id: None, after_job.db_id: None}
