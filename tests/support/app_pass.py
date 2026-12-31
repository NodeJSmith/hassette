"""The harness for app-pass tests: deploy app files and a TOML file, edit them, and refresh.

``refresh()`` stands in for the file watcher and returns once the pass it asked for has ended, so nothing polls.
"""

import asyncio
import os
import shutil
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from hassette_wire import ResourceStatus

from hassette.config.classes import AppManifest
from hassette.testing import HassetteHarness
from hassette.types import Topic
from tests.support import app_pass_probe as probe
from tests.support.harness import preserve_config
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, create_app_manifest, write_app, write_app_toml

if TYPE_CHECKING:
    from hassette.core.app_lifecycle.handler import AppHandler

PLAIN_APP = """
from hassette import App
from {helper} import VALUE


class {class_name}(App):
    def value(self) -> int:
        return VALUE
"""


LOGGING_APP = """
from hassette import App
from tests.support.app_pass_probe import LOG


class {class_name}(App):
    async def on_initialize(self) -> None:
        LOG.append(f"start {{self.instance_name}}")

    async def on_shutdown(self) -> None:
        LOG.append(f"stop {{self.instance_name}}")
"""


def new_helper_name() -> str:
    """A helper module name no other test uses, so a module left in ``sys.modules`` can't stand in for it."""
    return f"helper_{os.urandom(4).hex()}"


class AppPassTestBase:
    """A running harness with no apps, a helper module name no other test uses, and ways to deploy and refresh."""

    harness: HassetteHarness
    handler: "AppHandler"
    app_dir: Path
    toml_file: Path
    helper: str

    @pytest.fixture
    def pass_harness(self, hassette_with_app_handler_custom_config: HassetteHarness) -> HassetteHarness:
        """The harness the tests run on. A test class that needs another one overrides this."""
        return hassette_with_app_handler_custom_config

    @pytest.fixture(autouse=True)
    async def setup(self, pass_harness: HassetteHarness) -> AsyncIterator[None]:
        self.harness = pass_harness
        self.handler = self.harness.app_handler
        self.app_dir = self.harness.config.apps.directory
        self.toml_file = next(iter(self.harness.config.toml_files))
        self.helper = new_helper_name()
        probe.reset()
        with preserve_config(self.harness.config):
            yield
        for path in self.app_dir.iterdir():
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        self.write_toml()  # the next test's harness reads this file at startup

    async def refresh(self) -> None:
        await asyncio.wait_for(self.handler.lifecycle.handle_change_event(frozenset()), HANG_GUARD_TIMEOUT_SECONDS)

    def write_helper(self, source: str) -> None:
        write_app(self.app_dir, f"{self.helper}.py", source)

    def write_source(self, manifest: AppManifest, source: str = PLAIN_APP, *, helper: str | None = None) -> None:
        write_app(
            manifest.app_dir,
            manifest.filename,
            source.format(helper=helper or self.helper, class_name=manifest.class_name),
        )

    def write_toml(self, *manifests: AppManifest, only_apps: tuple[str, ...] = ()) -> None:
        write_app_toml(self.toml_file, app_dir=self.app_dir, apps=list(manifests), only_apps=only_apps)

    async def deploy(
        self,
        *suffixes: str,
        source: str = PLAIN_APP,
        helpers: Mapping[str, str] | None = None,
        app_config: "dict[str, Any] | list[dict[str, Any]] | None" = None,
        **fields: Any,
    ) -> list[AppManifest]:
        """Write each app and a TOML naming them all, then refresh."""
        manifests = [create_app_manifest(name, self.app_dir, app_config=app_config) for name in suffixes]
        manifests = [edited(manifest, **fields) for manifest in manifests]
        for suffix, manifest in zip(suffixes, manifests, strict=True):
            self.write_source(manifest, source, helper=(helpers or {}).get(suffix))
        self.write_toml(*manifests)
        await self.refresh()
        return manifests

    def running(self, manifest: AppManifest, name: str | None = None) -> Any:
        app = self.handler.get(manifest.app_key, instance_name=name)
        assert app is not None, f"expected {manifest.app_key} to be running"
        return app

    def status(self, manifest: AppManifest, name: str | None = None) -> ResourceStatus | None:
        return self.handler.registry.get_status(manifest.app_key, name or manifest.app_key)

    async def next_load_completed(self) -> asyncio.Event:
        """An event set when the next pass tells the dashboard to refetch."""
        done = asyncio.Event()

        async def on_completed() -> None:
            done.set()

        self.harness.hassette.bus.on(
            topic=Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED, handler=on_completed, name="tests.app_pass", once=True
        )
        return done


def edited(manifest: AppManifest, **fields: Any) -> AppManifest:
    """A copy of ``manifest`` with ``fields`` set, so the TOML writer includes them."""
    return AppManifest.model_validate({**manifest.model_dump(exclude_unset=True), **fields})
