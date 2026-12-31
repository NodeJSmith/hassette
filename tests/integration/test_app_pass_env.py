"""An app's settings in a ``.env`` file: which passes read them again, and which apps an edit restarts."""

import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from hassette_wire import ResourceStatus

from hassette.config import HassetteConfig
from hassette.testing import HassetteHarness
from tests.support.app_pass import AppPassTestBase
from tests.support.app_staging_helpers import build_config_class
from tests.support.fixtures import run_hassette_startup_tasks
from tests.support.helpers import write_app_toml

ENV_KEY = "APP_PASS_ENV_API_KEY"
OTHER_KEY = "APP_PASS_ENV_UNRELATED"

ENV_APP = f"""
from hassette import App, AppConfig
from pydantic import Field


class EnvConfig(AppConfig):
    api_key: str = Field(validation_alias="{ENV_KEY}")


class {{class_name}}(App[EnvConfig]):
    def api_key(self) -> str:
        return self.app_config.api_key
"""

PLAIN_ENV_APP = """
from hassette import App


class {class_name}(App):
    pass
"""


class TestDotEnvEdits(AppPassTestBase):
    @pytest.fixture
    async def pass_harness(  # pyright: ignore[reportIncompatibleVariableOverride]
        self,
        hassette_harness: Callable[[HassetteConfig], HassetteHarness],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> AsyncIterator[HassetteHarness]:
        """A harness on a config that reads a ``.env`` file, which startup copied into ``os.environ``."""
        # Registers both names with monkeypatch, so what startup sets is gone again after the test.
        for key in (ENV_KEY, OTHER_KEY):
            monkeypatch.setenv(key, "x")
            monkeypatch.delenv(key)
        self.env_file = tmp_path / "test.env"
        self.write_env("first")
        app_dir = tmp_path / "apps"
        app_dir.mkdir()
        toml_file = tmp_path / "hassette.toml"
        write_app_toml(toml_file, app_dir=app_dir, apps=[])
        config_class = build_config_class(toml_file=toml_file, env_files=[self.env_file], scratch_dir=tmp_path / "data")
        config = config_class(import_dot_env_files=True)
        run_hassette_startup_tasks(config)
        assert os.environ[ENV_KEY] == "first"
        async with hassette_harness(config) as harness:
            yield harness

    def write_env(self, api_key: str | None, *, unrelated: str = "1") -> None:
        lines = [f"{OTHER_KEY}={unrelated}"] + ([f"{ENV_KEY}={api_key}"] if api_key is not None else [])
        self.env_file.write_text("\n".join(lines) + "\n")

    async def test_a_refresh_restarts_only_the_app_whose_value_changed(self) -> None:
        reader, plain = await self.deploy("envreader", "envplain", source=ENV_APP)
        self.write_source(plain, PLAIN_ENV_APP)
        await self.refresh()
        before = (self.running(reader), self.running(plain))

        self.write_env("second")
        result = await self.handler.reload_changed()

        assert self.running(reader) is not before[0]
        assert self.running(reader).api_key() == "second"
        assert self.running(plain) is before[1]
        assert [app.app_key for app in result] == [reader.app_key]

    async def test_an_edit_to_a_variable_no_app_reads_restarts_nothing(self) -> None:
        (reader,) = await self.deploy("envunrelated", source=ENV_APP)
        before = self.running(reader)

        self.write_env("first", unrelated="2")
        await self.refresh()

        assert self.running(reader) is before

    async def test_a_first_refresh_after_a_start_restarts_nothing(self) -> None:
        """The class isn't loaded when the pass that starts an app plans it, so its values are read after the import."""
        (reader,) = await self.deploy("envsteady", source=ENV_APP)
        before = self.running(reader)

        await self.refresh()

        assert self.running(reader) is before

    @pytest.mark.parametrize("action", ["reload_app", "stop_then_start"])
    async def test_an_app_reads_the_file_again_whenever_it_starts(self, action: str) -> None:
        reader, sibling = await self.deploy("envstart", "envsibling", source=ENV_APP)
        before = self.running(sibling)

        self.write_env("second")
        if action == "reload_app":
            await self.handler.reload_app(reader.app_key)
        else:
            await self.handler.stop_app(reader.app_key)
            await self.handler.start_app(reader.app_key)

        assert self.running(reader).api_key() == "second"
        assert self.running(sibling) is before, "acting on one app must not restart another"

    async def test_adding_the_missing_value_starts_the_app_that_failed_without_it(self) -> None:
        self.write_env(None)
        os.environ.pop(ENV_KEY, None)
        (reader,) = await self.deploy("envmissing", source=ENV_APP)
        assert self.status(reader) is ResourceStatus.FAILED

        self.write_env("added")
        await self.refresh()

        assert self.running(reader).api_key() == "added"

    async def test_a_value_removed_from_the_file_is_gone(self) -> None:
        (reader,) = await self.deploy("envremoved", source=ENV_APP)
        assert self.running(reader).api_key() == "first"

        self.write_env(None)
        await self.refresh()

        assert self.status(reader) is ResourceStatus.FAILED

    async def test_a_real_environment_variable_still_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(ENV_KEY, "from the environment")
        (reader,) = await self.deploy("envreal", source=ENV_APP)
        before = self.running(reader)

        self.write_env("second")
        await self.refresh()

        assert self.running(reader) is before
        assert before.api_key() == "from the environment"

    async def test_a_value_set_in_the_config_makes_the_variable_irrelevant(self) -> None:
        (reader,) = await self.deploy(
            "envconfig", source=ENV_APP, app_config={"instance_name": "envconfig", ENV_KEY: "from the config"}
        )
        before = self.running(reader)

        self.write_env("second")
        await self.refresh()

        assert self.running(reader) is before
        assert before.api_key() == "from the config"
