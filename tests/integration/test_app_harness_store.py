"""Integration tests for the app store inside AppTestHarness: framework-owned setup and store= seeding."""

import pytest
from hassette_wire import ResourceStatus

from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class QuietApp(App[AppConfig]):
    """App that does nothing on start, for seeding tests that only need the harness."""


async def test_store_usable_when_before_initialize_override_skips_super():
    """Store initialization is framework-owned: overriding before_initialize without super() keeps self.store usable."""
    seen: list[object] = []

    class NoSuperApp(App[AppConfig]):
        async def before_initialize(self) -> None:
            pass

        async def on_initialize(self) -> None:
            await self.store.set("key", "value")
            seen.append(await self.store.get("key"))

    async with AppTestHarness(NoSuperApp, config={"instance_name": "no_super_app"}) as harness:
        assert harness.app.status == ResourceStatus.RUNNING

    assert seen == ["value"]


async def test_store_seed_is_visible_in_on_initialize():
    """store= seeds are written before the app starts, so on_initialize reads them (#3697)."""
    seen: list[object] = []

    class ReadsStoredState(App[AppConfig]):
        async def on_initialize(self) -> None:
            seen.append(await self.store.get("last_seen"))
            seen.append(await self.store.get("people"))

    seed = {"last_seen": "2026-01-01T07:00:00-06:00", "people": {"ann"}}
    async with AppTestHarness(ReadsStoredState, config={"instance_name": "reads_stored"}, store=seed) as harness:
        await harness.app.store.set("written_by_test", 3)
        assert await harness.app.store.get("written_by_test") == 3

    assert seen == ["2026-01-01T07:00:00-06:00", ["ann"]]


async def test_store_seed_rejects_an_unserializable_value():
    class Plain:
        pass

    with pytest.raises(TypeError, match="'bad'"):
        async with AppTestHarness(QuietApp, config={"instance_name": "quiet"}, store={"bad": Plain()}):
            pass
