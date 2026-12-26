"""``AppTestHarness`` startup and teardown failures: what entering or exiting the harness raises (#1328)."""

import asyncio

import pytest
from hassette_wire import ResourceStatus

from hassette import context
from hassette.app.app import App, AppSync
from hassette.app.app_config import AppConfig
from hassette.core.app_lifecycle.service import AppLifecycleService
from hassette.testing import AppTestHarness
from hassette.testing._harness import HassetteHarness
from hassette.testing._harness_support import Timeouts
from hassette.testing.app_harness import AppTestScope


class SensorConfig(AppConfig):
    test_entity: str = "sensor.test"


class SensorApp(App[SensorConfig]):
    async def on_initialize(self) -> None:
        pass


async def test_cleanup_on_aenter_failure():
    """If __aenter__ fails partway through, the previous root is current again."""
    before = context.try_get_hassette()

    class BrokenApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            raise RuntimeError("Intentional failure during on_initialize")

    with pytest.raises(RuntimeError, match="Intentional failure"):
        async with AppTestHarness(BrokenApp, config={"instance_name": "broken_app"}):
            pass  # Should not reach here

    after = context.try_get_hassette()
    assert after is before, f"Root leaked: before={before!r}, after={after!r}"


class InitFailureError(Exception):
    pass


class InitFailsApp(App[SensorConfig]):
    async def on_initialize(self) -> None:
        raise InitFailureError("cover.garage_door is not configured")


def add_failing_teardown_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register one extra teardown step that raises, first on the exit stack so it unwinds after the real teardown."""
    setup = AppTestHarness._setup

    def broken_teardown_step() -> None:
        raise OSError("teardown broke")

    async def setup_with_broken_step(self: AppTestHarness, scope: AppTestScope) -> None:
        scope.exit_stack.callback(broken_teardown_step)
        await setup(self, scope)

    monkeypatch.setattr(AppTestHarness, "_setup", setup_with_broken_step)


async def test_initialize_failure_raises_original_promptly(monkeypatch: pytest.MonkeyPatch):
    """An ``on_initialize`` exception is raised from harness entry as itself, well before the readiness timeout."""
    loop = asyncio.get_running_loop()
    marks: dict[str, float] = {}
    harness_start = HassetteHarness.start
    unwind = AppTestScope.unwind

    # Time only the app attempt: from the framework services being ready to the harness starting its unwind.
    async def start_then_mark(self: HassetteHarness) -> None:
        await harness_start(self)
        marks["services_ready"] = loop.time()

    async def mark_then_unwind(self: AppTestScope, exc: BaseException | None) -> None:
        marks.setdefault("unwind_started", loop.time())
        await unwind(self, exc)

    monkeypatch.setattr(HassetteHarness, "start", start_then_mark)
    monkeypatch.setattr(AppTestScope, "unwind", mark_then_unwind)

    with pytest.raises(InitFailureError, match=r"cover\.garage_door") as exc_info:
        async with AppTestHarness(InitFailsApp, config={"instance_name": "init_fails"}):
            pass
    elapsed = marks["unwind_started"] - marks["services_ready"]

    assert elapsed < Timeouts.WAIT_FOR_READY / 2, f"app startup failure took {elapsed:.2f}s to propagate"
    notes = exc_info.value.__notes__
    assert any("InitFailsApp" in n and "init_fails" in n for n in notes), notes


async def test_appsync_initialize_failure_raises_original():
    """An ``AppSync`` app's ``on_initialize_sync`` failure surfaces the same way, through the sync hook's thread."""

    class FailingSyncApp(AppSync[SensorConfig]):
        def on_initialize_sync(self) -> None:
            raise InitFailureError("sync registration failed")

    with pytest.raises(InitFailureError, match="sync registration failed"):
        async with AppTestHarness(FailingSyncApp, config={"instance_name": "failing_sync_app"}):
            pass


async def test_initialize_hang_still_times_out(monkeypatch: pytest.MonkeyPatch):
    """An ``on_initialize`` that never returns ends in a ``TimeoutError`` whose note names the app and the limit."""
    monkeypatch.setattr(AppLifecycleService, "startup_timeout", 0.2)

    class HangsApp(App[SensorConfig]):
        async def on_initialize(self) -> None:
            await asyncio.Event().wait()

    with pytest.raises(TimeoutError, match=r"HangsApp(.|\n)*within 0\.2s"):
        async with AppTestHarness(HangsApp, config={"instance_name": "hangs"}):
            pass


class StoppedWhileStartingApp(App[SensorConfig]):
    async def on_initialize(self) -> None:
        self.hassette.app_handler.registry.set_status(self.app_key, self.instance_name, ResourceStatus.STOPPING)


async def test_an_app_stopped_while_starting_fails_entry():
    """Production records no error for such an app; entry must not hand over an app that isn't running."""
    with pytest.raises(RuntimeError, match=r"StoppedWhileStartingApp .* didn't start"):
        async with AppTestHarness(StoppedWhileStartingApp, config={"instance_name": "stopped"}):
            pytest.fail("entry should have failed")


async def test_teardown_failure_does_not_mask_startup_failure(monkeypatch: pytest.MonkeyPatch):
    """A teardown step that raises after a failed startup becomes a note on the startup failure, not its replacement."""
    add_failing_teardown_step(monkeypatch)
    before = context.try_get_hassette()

    with pytest.raises(InitFailureError) as exc_info:
        async with AppTestHarness(InitFailsApp, config={"instance_name": "init_fails"}):
            pass

    assert any("OSError: teardown broke" in n for n in exc_info.value.__notes__), exc_info.value.__notes__
    assert context.try_get_hassette() is before


async def test_teardown_failure_does_not_mask_test_body_failure(monkeypatch: pytest.MonkeyPatch):
    """The same holds at exit: a failing test body stays the failure, with the teardown failure as a note."""
    add_failing_teardown_step(monkeypatch)

    with pytest.raises(AssertionError, match="body failed") as exc_info:
        async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}):
            raise AssertionError("body failed")

    assert any("OSError: teardown broke" in n for n in exc_info.value.__notes__), exc_info.value.__notes__


async def test_teardown_failure_raises_after_clean_body(monkeypatch: pytest.MonkeyPatch):
    """With nothing else failing, a teardown failure raises as itself."""
    add_failing_teardown_step(monkeypatch)

    with pytest.raises(OSError, match="teardown broke"):
        async with AppTestHarness(SensorApp, config={"instance_name": "sensor_app"}):
            pass
