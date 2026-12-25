"""Outcomes set on ``harness.api``, seen from an app running under ``AppTestHarness``."""

from types import MappingProxyType
from typing import Any

import pytest
from pydantic import SecretStr

from hassette import App, AppConfig, AppSync
from hassette.exceptions import CommandNotSentError
from hassette.testing import AppTestHarness
from hassette.testing.api_outcomes import response_data

CONFIG = {"instance_name": "outcomes"}


class ForecastApp(App[AppConfig]):
    """Reads a forecast when triggered and recovers from any error, as a careful app does."""

    recovered: Exception | None = None

    async def on_initialize(self) -> None:
        self.bus.on_state_change("sensor.trigger", handler=self.on_trigger, name="trigger")

    async def on_trigger(self) -> None:
        try:
            await self.api.call_service("weather", "get_forecasts", return_response=True)
        except Exception as exc:
            self.recovered = exc


class UncaughtForecastApp(ForecastApp):
    async def on_trigger(self) -> None:
        await self.api.call_service("weather", "get_forecasts", return_response=True)


class StartupApp(App[AppConfig]):
    reached_home_assistant = True

    async def on_initialize(self) -> None:
        try:
            await self.api.turn_on("light.porch")
        except CommandNotSentError:
            self.reached_home_assistant = False


class SyncStartupApp(AppSync[AppConfig]):
    reached_home_assistant = True

    def on_initialize_sync(self) -> None:
        try:
            self.api.sync.turn_on("light.porch")
        except CommandNotSentError:
            self.reached_home_assistant = False


async def trigger(harness: AppTestHarness) -> None:
    await harness.simulate_state_change("sensor.trigger", old_value="off", new_value="on")


async def trigger_with_result(harness: AppTestHarness, result: Any) -> None:
    harness.api.set_outcome("call_service", lambda _call: result)
    await trigger(harness)


async def test_missing_response_data_fails_the_block_even_when_the_app_caught_the_error() -> None:
    harness = AppTestHarness(ForecastApp, config=CONFIG)
    with pytest.raises(NotImplementedError, match=r"weather\.get_forecasts") as caught:
        async with harness:
            await trigger(harness)
    # Reported once, by the fake: the app's own except kept it from failing the handler.
    assert harness.app_failures() == [caught.value]


async def test_an_uncaught_missing_response_is_raised_once_without_repeating_itself() -> None:
    harness = AppTestHarness(UncaughtForecastApp, config=CONFIG)
    with pytest.raises(NotImplementedError) as caught:
        async with harness:
            await trigger(harness)
    assert not [note for note in getattr(caught.value, "__notes__", []) if "Also failed" in note]


async def test_an_unusable_function_result_fails_the_block_even_when_the_app_caught_the_error() -> None:
    harness = AppTestHarness(ForecastApp, config=CONFIG)
    with pytest.raises(TypeError, match="An outcome function must return"):
        async with harness:
            await trigger_with_result(harness, "sunny")


async def test_response_data_that_contains_itself_fails_the_block_even_when_the_app_caught_the_error() -> None:
    forecast: dict[str, Any] = {}
    forecast["weather.home"] = forecast
    harness = AppTestHarness(ForecastApp, config=CONFIG)
    # "Circular reference" is json.dumps's own check: recursing to the limit instead gives a traceback so deep that
    # formatting it can time out the drain.
    with pytest.raises(TypeError, match=r"what Home Assistant could send as JSON: Circular reference"):
        async with harness:
            await trigger_with_result(harness, forecast)


def test_response_data_rejects_nan() -> None:
    with pytest.raises(TypeError, match="what Home Assistant could send as JSON"):
        response_data({"temperature": float("nan")})


def test_response_data_converts_secrets_and_other_mappings() -> None:
    data = {"key": SecretStr("s3cret"), "nested": MappingProxyType({"items": (1, SecretStr("two"))})}
    assert response_data(data) == {"key": "s3cret", "nested": {"items": [1, "two"]}}


async def test_a_configured_failure_the_app_catches_passes() -> None:
    async with AppTestHarness(ForecastApp, config=CONFIG) as harness:
        harness.api.set_outcome("call_service", CommandNotSentError("down"))
        await trigger(harness)
        assert isinstance(harness.app.recovered, CommandNotSentError)


async def test_outcomes_no_call_used_do_not_fail_the_block() -> None:
    async with AppTestHarness(ForecastApp, config=CONFIG) as harness:
        harness.api.set_outcome("turn_off", CommandNotSentError("never called"))
        harness.api.set_outcome("call_service", [CommandNotSentError("used"), CommandNotSentError("left over")])
        await trigger(harness)
    assert harness.app_failures() == []


@pytest.mark.parametrize("app_cls", [StartupApp, SyncStartupApp])
async def test_an_outcome_set_before_the_start_reaches_startup_code(
    app_cls: type[StartupApp] | type[SyncStartupApp],
) -> None:
    async with AppTestHarness(app_cls, config=CONFIG, start_app=False) as harness:
        harness.api.set_outcome("turn_on", CommandNotSentError("down"), entity_id="light.porch")
        await harness.start_app()
        assert harness.app.reached_home_assistant is False
        harness.api.assert_called("turn_on", entity_id="light.porch")
