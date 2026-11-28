"""Reload-all through the real lifecycle, loader and config on app files a test edits (spec 162).

Like ``test_hot_reload``, most watcher cases emit the file-watcher event directly instead of running the watcher;
``TestRealWatcherBurst`` runs the real ``FileWatcherService``. Reloads are observed through app state events and
instance state, never log text.
"""

import asyncio
import os
import shutil
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

import pytest
from hassette_wire import ResourceStatus

import hassette.core.app_lifecycle_changes as app_lifecycle_changes
from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle_changes import AppRestart
from hassette.core.app_lifecycle_common import ActionOutcomes
from hassette.core.file_watcher import DEBOUNCE_MILLISECONDS
from hassette.events import HassetteAppStateEvent
from hassette.exceptions import ReloadBusyError, ReloadConfigInvalidError, ReloadSyntaxError
from hassette.schemas.app_outcomes import OutcomeResult
from hassette.testing import HassetteHarness, wait_for
from hassette.types import Topic
from hassette.utils.app_modules import evict_apps_package
from tests.support.harness import preserve_config
from tests.support.helpers import (
    create_app_manifest,
    emit_change_and_wait_for_app_status,
    write_app,
    write_app_toml,
)

if TYPE_CHECKING:
    from hassette.app.app import App
    from hassette.app.app_config import AppConfig
    from hassette.config import HassetteConfig
    from hassette.core.app_handler import AppHandler

APP_SOURCE = """
from hassette import App
from {helper} import VALUE


class {class_name}(App):
    def helper_value(self) -> int:
        return VALUE
"""

COUNTER_APP_SOURCE = """
from hassette import App
import {helper}


class {class_name}(App):
    def bump(self) -> None:
        {helper}.COUNTER += 1

    def counter(self) -> int:
        return {helper}.COUNTER
"""

RELOAD_WAIT_SECONDS = 10.0
"""Generous bound on one reload finishing; every wait on it is gated on a signal, so it only bounds a hang."""


@pytest.fixture
async def harness(
    request: pytest.FixtureRequest,
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config_with_temp_path: "HassetteConfig",
) -> "AsyncIterator[HassetteHarness]":
    """The app handler harness (plus the real file watcher when the test class sets ``with_real_watcher``).

    Its config is restored and its temp app dir emptied after each test.
    """
    builder = hassette_harness(test_config_with_temp_path).with_app_handler().with_scheduler()
    if getattr(request.cls, "with_real_watcher", False):
        builder = builder.with_file_watcher()
    async with builder as started:
        app_dir = started.config.apps.directory
        with preserve_config(started.config):
            yield started
        for path in app_dir.iterdir():
            if path.is_file():
                path.unlink()
            elif path.is_dir() and path.name == "__pycache__":
                shutil.rmtree(path)


def module_value(app: "App[AppConfig]") -> int:
    """The ``VALUE`` this instance's own class sees, which an instance left on old code would report as old."""
    return app.helper_value()  # pyright: ignore[reportAttributeAccessIssue]


@dataclass
class ReconcileObserver:
    """Records the bus's app state changes and reconcile completions, so a test counts reloads by event."""

    transitions: list[tuple[str, ResourceStatus]] = field(default_factory=list)
    completed: int = 0

    @classmethod
    async def attach(cls, harness: HassetteHarness) -> "ReconcileObserver":
        observer = cls()
        bus = harness.hassette.bus

        async def on_state(event: HassetteAppStateEvent) -> None:
            data = event.payload.data
            observer.transitions.append((data.app_key, data.status))

        async def on_completed() -> None:
            observer.completed += 1

        await bus.on_app_state_changed(handler=on_state, name="tests.reload_all.observer.state")
        await bus.on(topic=Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED, handler=on_completed, name="tests.reload_all.done")
        return observer

    def count(self, app_key: str, status: ResourceStatus) -> int:
        """How many times ``app_key`` reached ``status``."""
        return sum(1 for key, reached in self.transitions if key == app_key and reached is status)


class ReloadAllTestBase:
    """Shared setup: the harness, its app dir and TOML, and a helper module every deployed app imports."""

    harness: HassetteHarness
    app_handler: "AppHandler"
    app_dir: Path
    toml_file: Path
    helper: str
    with_real_watcher: ClassVar[bool] = False

    @pytest.fixture(autouse=True)
    def setup(self, harness: HassetteHarness) -> None:
        self.harness = harness
        self.app_handler = harness.app_handler
        self.app_dir = harness.config.apps.directory
        self.toml_file = next(iter(harness.config.toml_files))
        # A unique bare module name, so no test imports a helper another test loaded.
        self.helper = f"helper_{os.urandom(4).hex()}"

    def write_helper(self, source: str) -> Path:
        return write_app(self.app_dir, f"{self.helper}.py", source)

    def write_apps(
        self,
        *suffixes: str,
        helpers: Mapping[str, str] | None = None,
        source: str = APP_SOURCE,
    ) -> list[AppManifest]:
        """Write each app (importing its helper, ``self.helper`` unless ``helpers`` maps its suffix) and the TOML."""
        manifests = [create_app_manifest(suffix=suffix, app_dir=self.app_dir) for suffix in suffixes]
        for suffix, manifest in zip(suffixes, manifests, strict=True):
            helper = (helpers or {}).get(suffix, self.helper)
            write_app(self.app_dir, manifest.filename, source.format(helper=helper, class_name=manifest.class_name))
        write_app_toml(self.toml_file, app_dir=self.app_dir, apps=manifests)
        return manifests

    async def deploy(
        self,
        *suffixes: str,
        status: ResourceStatus = ResourceStatus.RUNNING,
        helpers: Mapping[str, str] | None = None,
        source: str = APP_SOURCE,
    ) -> list[AppManifest]:
        """Write the apps and announce them, then wait for ``status`` and for the reconcile to release its lock."""
        manifests = self.write_apps(*suffixes, helpers=helpers, source=source)
        completed = asyncio.Event()

        async def on_completed() -> None:
            self.harness.hassette.task_bucket.post_to_loop(completed.set)

        await self.harness.hassette.bus.on(
            topic=Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED,
            handler=on_completed,
            once=True,
            name="tests.reload_all.deploy_done",
            if_exists="replace",
        )
        await emit_change_and_wait_for_app_status(
            self.harness.hassette,
            {self.toml_file, *(manifest.full_path for manifest in manifests)},
            *(manifest.app_key for manifest in manifests),
            status=status,
        )
        # The app-state event fires while the reconcile still holds the lock, and an immediate fail-fast
        # reload_all() would get ReloadBusyError.
        await asyncio.wait_for(completed.wait(), timeout=RELOAD_WAIT_SECONDS)
        await wait_for(self.is_idle, timeout=RELOAD_WAIT_SECONDS, desc="the deploy's reconcile to release its lock")
        return manifests

    def is_idle(self) -> bool:
        return not self.app_handler.is_reload_running()

    def running(self, app_key: str) -> "App[AppConfig]":
        app = self.app_handler.registry.get(app_key)
        assert app is not None, f"expected {app_key} to be running"
        return app


class TestManualReloadAll(ReloadAllTestBase):
    async def test_a_helper_edit_reaches_every_app(self) -> None:
        self.write_helper("VALUE = 1\n")
        first, second = await self.deploy("rafirst", "rasecond")
        self.write_helper("VALUE = 2\n")

        result = await self.app_handler.reload_all()

        assert module_value(self.running(first.app_key)) == 2
        assert module_value(self.running(second.app_key)) == 2
        assert set(result.apps) == {first.app_key, second.app_key}
        assert result.count(OutcomeResult.SUCCEEDED) == 2

    async def test_a_syntax_error_refuses_before_anything_stops(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rasyntax")
        before = self.running(manifest.app_key)
        self.write_helper("VALUE = 1\ndef broken(:\n")

        with pytest.raises(ReloadSyntaxError, match=rf"^{self.helper}\.py:2: "):
            await self.app_handler.reload_all()

        assert self.running(manifest.app_key) is before

    async def test_an_invalid_config_refuses_before_anything_stops(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rainvalid")
        before = self.running(manifest.app_key)
        self.toml_file.write_text("[hassette\nnot toml")

        with pytest.raises(ReloadConfigInvalidError):
            await self.app_handler.reload_all()

        assert self.running(manifest.app_key) is before

    async def test_an_app_that_failed_on_the_old_helper_recovers(self) -> None:
        self.write_helper("OTHER = 1\n")  # no VALUE: the app's import fails
        (manifest,) = await self.deploy("rafailed", status=ResourceStatus.FAILED)
        assert manifest.app_key in self.app_handler.registry.tracked_app_keys()
        self.write_helper("VALUE = 3\n")

        result = await self.app_handler.reload_all()

        assert module_value(self.running(manifest.app_key)) == 3
        assert result.count(OutcomeResult.SUCCEEDED) == 1

    async def test_a_stopped_app_stays_stopped_and_starts_on_the_new_code(self) -> None:
        self.write_helper("VALUE = 1\n")
        kept, stopped = await self.deploy("rakept", "rastopped")
        await self.app_handler.stop_app(stopped.app_key)
        self.write_helper("VALUE = 4\n")

        result = await self.app_handler.reload_all()

        assert stopped.app_key not in result.apps
        assert self.app_handler.registry.get(stopped.app_key) is None
        assert module_value(self.running(kept.app_key)) == 4
        await self.app_handler.start_app(stopped.app_key)
        assert module_value(self.running(stopped.app_key)) == 4

    async def test_a_stopped_app_stays_stopped_when_only_its_class_name_changed(self) -> None:
        """A config-only reimport field is not a file edit, so it doesn't bring a hand-stopped autostart app back."""
        self.write_helper("VALUE = 1\n")
        kept, stopped = await self.deploy("rakeptcls", "rastoppedcls")
        await self.app_handler.stop_app(stopped.app_key)
        renamed_class = "RenamedStoppedApp"
        write_app(self.app_dir, stopped.filename, APP_SOURCE.format(helper=self.helper, class_name=renamed_class))
        renamed = stopped.model_copy(update={"class_name": renamed_class})
        write_app_toml(self.toml_file, app_dir=self.app_dir, apps=[kept, renamed])

        result = await self.app_handler.reload_all()

        assert stopped.app_key not in result.apps
        assert self.app_handler.registry.get(stopped.app_key) is None
        assert kept.app_key in result.apps

    async def test_a_stopped_app_whose_own_file_changed_restarts_under_a_watcher_event(self) -> None:
        """The watcher's reimport rule still holds: an edit to a hand-stopped autostart app's own file restarts it."""
        self.write_helper("VALUE = 1\n")
        (stopped,) = await self.deploy("rastoppedfile")
        await self.app_handler.stop_app(stopped.app_key)
        write_app(
            self.app_dir, stopped.filename, APP_SOURCE.format(helper=self.helper, class_name=stopped.class_name) + "\n"
        )

        await self.app_handler.lifecycle.handle_change_event(frozenset({stopped.full_path}))

        await wait_for(
            lambda: self.app_handler.registry.get(stopped.app_key) is not None, desc="the edited stopped app restarts"
        )

    async def test_a_busy_reload_refuses_without_waiting(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rabusy")
        before = self.running(manifest.app_key)
        lock = self.app_handler.lifecycle._reconcile_lock
        await lock.acquire()
        try:
            with pytest.raises(ReloadBusyError) as info:
                await asyncio.wait_for(self.app_handler.reload_all(), timeout=1)
            assert str(info.value) == "Another app start or reload is still running"
        finally:
            lock.release()
        assert self.running(manifest.app_key) is before

    async def test_a_busy_app_refuses_naming_it(self) -> None:
        """The refusal comes before the config is adopted, so an edit on disk leaves the config and registry as is."""
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rabusykey")
        added = create_app_manifest(suffix="rabusyadd", app_dir=self.app_dir)
        write_app(self.app_dir, added.filename, APP_SOURCE.format(helper=self.helper, class_name=added.class_name))
        write_app_toml(self.toml_file, app_dir=self.app_dir, apps=[manifest, added])
        lock = self.app_handler.lifecycle._get_app_key_lock(manifest.app_key)
        await lock.acquire()
        try:
            with pytest.raises(ReloadBusyError) as info:
                await self.app_handler.reload_all()
        finally:
            lock.release()

        assert repr(manifest.app_key) in str(info.value)
        assert not self.app_handler.lifecycle._reconcile_lock.busy
        assert set(self.harness.config.apps.manifests) == {manifest.app_key}
        assert set(self.app_handler.registry.manifests) == {manifest.app_key}

    async def test_apps_stop_before_the_eviction_and_start_after_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Evicting while an old instance still ran would let its teardown import the new code (spec 162 D12)."""
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("raorder")
        self.write_helper("VALUE = 8\n")
        at_eviction: list[object] = []
        evict = evict_apps_package

        def recording_evict(roots: frozenset[Path]) -> list[str]:
            at_eviction.append(self.app_handler.registry.get(manifest.app_key))
            return evict(roots)

        monkeypatch.setattr(app_lifecycle_changes, "evict_apps_package", recording_evict)

        await self.app_handler.reload_all()

        assert at_eviction == [None]
        assert module_value(self.running(manifest.app_key)) == 8

    async def test_a_failed_eviction_still_restarts_the_apps(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("raevictfail")
        before = self.running(manifest.app_key)

        def failing_evict(_roots: frozenset[Path]) -> list[str]:
            raise RuntimeError("eviction broke")

        monkeypatch.setattr(app_lifecycle_changes, "evict_apps_package", failing_evict)

        result = await self.app_handler.reload_all()

        after = self.running(manifest.app_key)
        assert after is not before
        assert self.app_handler.registry.get_status(manifest.app_key, after.instance_name) is ResourceStatus.RUNNING
        assert result.count(OutcomeResult.SUCCEEDED) == 1

    async def test_a_helper_that_raises_fails_only_the_apps_importing_it(self) -> None:
        """One bad helper marks the apps that import it FAILED; an app on another helper starts on the new code."""
        sound_helper = f"helper_{os.urandom(4).hex()}"
        self.write_helper("VALUE = 1\n")
        write_app(self.app_dir, f"{sound_helper}.py", "VALUE = 1\n")
        broken, sound = await self.deploy("rabroken", "rasound", helpers={"rasound": sound_helper})
        self.write_helper('raise RuntimeError("helper exploded")\n')
        write_app(self.app_dir, f"{sound_helper}.py", "VALUE = 2\n")

        result = await self.app_handler.reload_all()

        registry = self.app_handler.registry
        assert registry.get_status(broken.app_key, broken.app_key) is ResourceStatus.FAILED
        assert registry.get(broken.app_key) is None
        failure = result.apps[broken.app_key].outcomes[0]
        assert failure.result is OutcomeResult.FAILED
        assert "helper exploded" in (failure.reason or "")
        assert result.apps[sound.app_key].outcomes[0].result is OutcomeResult.SUCCEEDED
        assert module_value(self.running(sound.app_key)) == 2

    async def test_module_state_a_running_app_changed_is_discarded(self) -> None:
        """A reload-all re-executes the helper, so a counter an app bumped is back at its initial value."""
        self.write_helper("COUNTER = 0\n")
        (manifest,) = await self.deploy("racounter", source=COUNTER_APP_SOURCE)
        old = self.running(manifest.app_key)
        for _ in range(3):
            old.bump()  # pyright: ignore[reportAttributeAccessIssue]
        assert old.counter() == 3, "Precondition: the running app changed module state"  # pyright: ignore[reportAttributeAccessIssue]

        await self.app_handler.reload_all()  # the helper's file is unchanged

        new = self.running(manifest.app_key)
        assert new is not old
        assert new.counter() == 0  # pyright: ignore[reportAttributeAccessIssue]

    async def test_modules_under_an_app_dir_the_edit_removed_are_evicted(self) -> None:
        self.write_helper("VALUE = 1\n")
        (kept,) = await self.deploy("radirkeep")
        other_dir = self.app_dir.parent / f"other_apps_{os.urandom(4).hex()}"
        other_helper = f"helper_{os.urandom(4).hex()}"
        try:
            write_app(other_dir, f"{other_helper}.py", "VALUE = 1\n")
            away = create_app_manifest(suffix="radiraway", app_dir=other_dir)
            write_app(other_dir, away.filename, APP_SOURCE.format(helper=other_helper, class_name=away.class_name))
            write_app_toml(self.toml_file, app_dir=self.app_dir, apps=[kept, away])
            await emit_change_and_wait_for_app_status(
                self.harness.hassette, {self.toml_file, away.full_path}, away.app_key
            )
            assert other_helper in sys.modules

            write_app_toml(self.toml_file, app_dir=self.app_dir, apps=[kept])
            result = await self.app_handler.reload_all()

            assert result.apps[away.app_key].action == "stop"
            assert other_helper not in sys.modules
        finally:
            shutil.rmtree(other_dir, ignore_errors=True)

    async def test_the_config_is_reread_removed_apps_stop_and_added_ones_start(self) -> None:
        self.write_helper("VALUE = 1\n")
        kept, removed = await self.deploy("rakeep", "raremove")
        added = create_app_manifest(suffix="raadd", app_dir=self.app_dir)
        write_app(self.app_dir, added.filename, APP_SOURCE.format(helper=self.helper, class_name=added.class_name))
        write_app_toml(self.toml_file, app_dir=self.app_dir, apps=[kept, added])

        result = await self.app_handler.reload_all()

        assert {key: app.action for key, app in result.apps.items()} == {
            kept.app_key: "reload",
            removed.app_key: "stop",
            added.app_key: "start",
        }
        assert self.app_handler.registry.get(removed.app_key) is None
        assert self.running(added.app_key) is not None
        assert result.count(OutcomeResult.FAILED) == 0

    async def test_a_waiting_reload_runs_after_the_busy_one(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rawait")
        self.write_helper("VALUE = 5\n")
        lock = self.app_handler.lifecycle._reconcile_lock
        await lock.acquire()
        task = asyncio.create_task(self.app_handler.reload_all(wait=True))
        try:
            # The reload counts as a claim on the lock once it is waiting for it, alongside this test's hold.
            await wait_for(lambda: lock.claims == 2, desc="the reload waiting for the reconcile lock")
            assert not task.done()
        finally:
            lock.release()

        await asyncio.wait_for(task, timeout=10)

        assert module_value(self.running(manifest.app_key)) == 5

    async def test_apps_importing_each_others_modules_share_one_copy(self) -> None:
        """An app that imports another app's module by package name loads it before that app restarts.

        The imported app's restart then reuses that copy instead of executing the file a second time, so both apps
        hold the same module and classes (spec 162, one generation).
        """
        self.write_helper("VALUE = 1\n")
        pkg = self.app_dir.name
        exec_log = self.app_dir.parent / f"exec_{os.urandom(4).hex()}.log"
        imported = create_app_manifest(suffix="rbimported", app_dir=self.app_dir)
        importer = create_app_manifest(suffix="raimporter", app_dir=self.app_dir)  # sorts first, so it restarts first
        write_app(
            self.app_dir,
            imported.filename,
            f"""
            from hassette import App

            with open({str(exec_log)!r}, "a") as log:
                log.write("x")


            class Shared:
                pass


            class {imported.class_name}(App):
                shared = Shared
            """,
        )
        write_app(
            self.app_dir,
            importer.filename,
            f"""
            from hassette import App
            from {pkg}.{imported.full_path.stem} import Shared


            class {importer.class_name}(App):
                shared = Shared
            """,
        )
        write_app_toml(self.toml_file, app_dir=self.app_dir, apps=[imported, importer])
        await emit_change_and_wait_for_app_status(
            self.harness.hassette,
            {self.toml_file, imported.full_path, importer.full_path},
            imported.app_key,
            importer.app_key,
        )
        exec_log.unlink(missing_ok=True)

        await self.app_handler.reload_all()

        # `shared` is a class attribute the generated apps define; App itself doesn't declare it.
        assert (
            vars(type(self.running(importer.app_key)))["shared"] is vars(type(self.running(imported.app_key)))["shared"]
        )
        assert exec_log.read_text() == "x"
        exec_log.unlink()

    async def test_a_start_cannot_interleave_with_a_reload_all(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A start of an app the reload-all isn't restarting waits for the reload-all, then loads the new code.

        Every path that creates instances runs under the reconcile lock, so a bootstrap start can't load the old
        helper in the window between the reload-all's restart plan and its eviction.
        """
        self.write_helper("VALUE = 1\n")
        restarted, parked = await self.deploy("rarestarted", "raparked")
        await self.app_handler.stop_app(parked.app_key)
        self.write_helper("VALUE = 2\n")
        lifecycle = self.app_handler.lifecycle
        entered = asyncio.Event()
        gate = asyncio.Event()
        stop_restarts = lifecycle._stop_restarts_unlocked

        async def gated_stop_restarts(restarts: list[AppRestart]) -> dict[str, ActionOutcomes]:
            entered.set()
            await gate.wait()
            return await stop_restarts(restarts)

        monkeypatch.setattr(lifecycle, "_stop_restarts_unlocked", gated_stop_restarts)
        reload_task = asyncio.create_task(self.app_handler.reload_all(wait=True))
        await asyncio.wait_for(entered.wait(), timeout=10)

        start_task = asyncio.create_task(lifecycle.start_apps({parked.app_key}))
        lock = lifecycle._reconcile_lock
        await wait_for(lambda: start_task.done() or lock.claims == 2, desc="the start waiting for the reconcile lock")
        interleaved = start_task.done()
        gate.set()
        await asyncio.wait_for(asyncio.gather(reload_task, start_task), timeout=10)

        assert not interleaved
        assert module_value(self.running(restarted.app_key)) == 2
        assert module_value(self.running(parked.app_key)) == 2

    def gate_initialization(self, monkeypatch: pytest.MonkeyPatch, gate: asyncio.Event) -> "dict[str, asyncio.Event]":
        """Hold every app's ``on_initialize`` until ``gate`` is set; the returned events say which apps reached it."""
        lifecycle = self.app_handler.lifecycle
        entered: dict[str, asyncio.Event] = {}
        initialize = lifecycle.initialize_instances

        async def gated_initialize(app_key: str, *args: object, **kwargs: object) -> None:
            entered.setdefault(app_key, asyncio.Event()).set()
            await gate.wait()
            await initialize(app_key, *args, **kwargs)  # pyright: ignore[reportArgumentType]

        monkeypatch.setattr(lifecycle, "initialize_instances", gated_initialize)
        return entered

    async def test_two_apps_initialize_at_the_same_time(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Starts of different apps hold the reconcile lock only to create instances, so they initialize together."""
        self.write_helper("VALUE = 1\n")
        first, second = await self.deploy("raovfirst", "raovsecond")
        await self.app_handler.stop_app(first.app_key)
        await self.app_handler.stop_app(second.app_key)
        gate = asyncio.Event()
        entered = self.gate_initialization(monkeypatch, gate)

        starts = [asyncio.create_task(self.app_handler.start_app(key)) for key in (first.app_key, second.app_key)]
        try:
            await wait_for(
                lambda: len(entered) == 2, timeout=RELOAD_WAIT_SECONDS, desc="both apps to reach initialization"
            )
            assert not self.app_handler.is_reload_running(), "Initialization runs outside the reconcile lock"
        finally:
            gate.set()
        await asyncio.wait_for(asyncio.gather(*starts), timeout=RELOAD_WAIT_SECONDS)

        assert module_value(self.running(first.app_key)) == 1
        assert module_value(self.running(second.app_key)) == 1

    async def test_a_reload_all_restarts_an_app_that_is_still_initializing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A start created before the reload-all but still initializing is waited for, then restarted on new code."""
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("raovslow")
        await self.app_handler.stop_app(manifest.app_key)
        gate = asyncio.Event()
        entered = self.gate_initialization(monkeypatch, gate)

        start = asyncio.create_task(self.app_handler.start_app(manifest.app_key))
        await wait_for(lambda: manifest.app_key in entered, timeout=RELOAD_WAIT_SECONDS, desc="the app to initialize")
        self.write_helper("VALUE = 2\n")
        reload_all = asyncio.create_task(self.app_handler.reload_all(wait=True))
        key_lock = self.app_handler.lifecycle._get_app_key_lock(manifest.app_key)
        await wait_for(
            lambda: key_lock.claims == 2, timeout=RELOAD_WAIT_SECONDS, desc="the reload-all waiting for the app's lock"
        )
        gate.set()
        await asyncio.wait_for(asyncio.gather(start, reload_all), timeout=RELOAD_WAIT_SECONDS)

        assert module_value(self.running(manifest.app_key)) == 2


class TestWatcherReloadAll(ReloadAllTestBase):
    """The file watcher's half: a helper edit reloads every app; a syntax error reloads none of them."""

    async def settle(self, observer: "ReconcileObserver", *, completed: int) -> None:
        """Wait for ``completed`` reconciles to finish and the reconcile lock to be free."""
        await wait_for(
            lambda: observer.completed >= completed,
            timeout=RELOAD_WAIT_SECONDS,
            desc=f"{completed} reconcile(s) to complete",
        )
        await wait_for(self.is_idle, timeout=RELOAD_WAIT_SECONDS, desc="the reconcile to release its lock")

    async def test_a_helper_edit_reloads_every_app_once(self) -> None:
        self.write_helper("VALUE = 1\n")
        first, second = await self.deploy("rawfirst", "rawsecond")
        observer = await ReconcileObserver.attach(self.harness)
        helper = self.write_helper("VALUE = 6\n")

        await emit_change_and_wait_for_app_status(
            self.harness.hassette, {helper, first.full_path}, first.app_key, second.app_key
        )
        await self.settle(observer, completed=1)

        assert module_value(self.running(first.app_key)) == 6
        assert module_value(self.running(second.app_key)) == 6
        assert observer.completed == 1
        for manifest in (first, second):
            assert observer.count(manifest.app_key, ResourceStatus.STOPPED) == 1
            assert observer.count(manifest.app_key, ResourceStatus.RUNNING) == 1

    async def test_one_event_with_several_helpers_reloads_once(self) -> None:
        """A single watcher event naming several helpers reloads once. The control for the real-watcher burst below."""
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rawburst")
        observer = await ReconcileObserver.attach(self.harness)
        helper = self.write_helper("VALUE = 9\n")
        other = write_app(self.app_dir, f"other_{self.helper}.py", "OTHER = 1\n")

        await emit_change_and_wait_for_app_status(self.harness.hassette, {helper, other}, manifest.app_key)
        await self.settle(observer, completed=1)

        assert module_value(self.running(manifest.app_key)) == 9
        assert observer.completed == 1
        assert observer.count(manifest.app_key, ResourceStatus.RUNNING) == 1

    async def test_a_helper_syntax_error_restarts_nothing(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rawsyntax")
        before = self.running(manifest.app_key)
        helper = self.write_helper("def broken(:\n")

        await self.app_handler.lifecycle.handle_change_event(frozenset({helper}))

        assert self.running(manifest.app_key) is before
        assert module_value(before) == 1

    async def test_an_invalid_config_skips_the_reload_all(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rawinvalid")
        before = self.running(manifest.app_key)
        helper = self.write_helper("VALUE = 7\n")
        self.toml_file.write_text("[hassette\nnot toml")

        await self.app_handler.lifecycle.handle_change_event(frozenset({helper, self.toml_file}))

        assert self.running(manifest.app_key) is before

    async def test_a_syntax_error_drops_only_the_reload_all(self) -> None:
        """The changed app file is still reimported, on the helper module already loaded."""
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rawpartial")
        before = self.running(manifest.app_key)
        helper = self.write_helper("def broken(:\n")

        await self.app_handler.lifecycle.handle_change_event(frozenset({helper, manifest.full_path}))

        after = self.running(manifest.app_key)
        assert after is not before
        assert module_value(after) == 1


class TestRealWatcherBurst(ReloadAllTestBase):
    """A burst of saves through the real ``FileWatcherService`` (watchfiles) ends with every app on the settled tree.

    The watcher may split a burst across polls, so the burst can cost more than one reload (spec 162 D5 accepts
    that). The test shows the outcome, which is the same however the watcher splits it.
    """

    with_real_watcher: ClassVar[bool] = True

    def runs_value(self, app_key: str, value: int) -> bool:
        """Whether ``app_key`` is running and its helper is at ``value``."""
        app = self.app_handler.registry.get(app_key)
        return app is not None and app.status is ResourceStatus.RUNNING and module_value(app) == value

    async def test_a_burst_of_saves_ends_with_every_app_on_the_final_helper(self) -> None:
        other_helper = f"helper_{os.urandom(4).hex()}"
        self.write_helper("VALUE = 1\n")
        write_app(self.app_dir, f"{other_helper}.py", "VALUE = 1\n")
        first, second = self.write_apps("rabfirst", "rabsecond", helpers={"rabsecond": other_helper})
        written_at = asyncio.get_running_loop().time()
        keys = (first.app_key, second.app_key)
        # The apps start from the watcher's own event for the files just written.
        for key in keys:
            await wait_for(lambda key=key: self.runs_value(key, 1), timeout=RELOAD_WAIT_SECONDS, desc=f"{key} to start")
        await wait_for(self.is_idle, timeout=RELOAD_WAIT_SECONDS, desc="the start's reconcile to release its lock")
        # timing: a save of a file the watcher saw change less than its grouping window ago is absorbed into that
        # group and never emitted, and nothing observable says the window has closed (#4526)
        await asyncio.sleep(max(0.0, written_at + DEBOUNCE_MILLISECONDS / 1000 - asyncio.get_running_loop().time()))

        # Several saves of both helpers in a row with no await between them: one burst inside a watcher poll.
        for revision in range(2, 8):
            self.write_helper(f"VALUE = {revision}\n")
            write_app(self.app_dir, f"{other_helper}.py", f"VALUE = {revision}\n")

        for key in keys:
            await wait_for(
                lambda key=key: self.runs_value(key, 7),
                timeout=RELOAD_WAIT_SECONDS,
                desc=f"{key} to run on the final helper",
            )
