"""Timing of one ``make_app`` block for a one-handler app: entry, one stubbed API call, and exit.

A unit-test suite pays this once per test, so it is the cost of ``make_app`` itself. Entry builds the offline root
and the doubles; the call touches one method double, the way a typical method test does.
"""

from pytest_benchmark.fixture import BenchmarkFixture

from hassette import App, AppConfig
from hassette.testing import make_app

from .conftest import RunAsync

CONFIG = {"instance_name": "bench_lights"}
ROUNDS = 20
"""Timed rounds, one block each; a block is slow enough that a few rounds keep the mean stable."""


class BenchLightsApp(App[AppConfig]):
    async def on_motion(self) -> None:
        await self.api.turn_on("light.kitchen")


async def one_block() -> None:
    async with make_app(BenchLightsApp, CONFIG) as app:
        await app.on_motion()
        app.api.turn_on.assert_awaited_once_with("light.kitchen")  # pyright: ignore[reportAttributeAccessIssue]


def test_make_app_block(benchmark: BenchmarkFixture, run_async: RunAsync) -> None:
    benchmark.pedantic(lambda: run_async(one_block()), rounds=ROUNDS, iterations=1, warmup_rounds=1)
