"""Boot a real ``Hassette`` with no Home Assistant, and tear it down afterwards."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

from hassette import Hassette
from hassette import context as hassette_context
from hassette.config import HassetteConfig
from hassette.config.models import AppsConfig, WebApiConfig
from hassette.testing import wait_for
from tests.support.helpers import cleanup_hassette_streams

WEBAPI_READY_TIMEOUT = 10.0


async def teardown_bare_hassette(hassette: Hassette, run_task: asyncio.Task) -> None:
    """Shut down a bare ``Hassette`` driven by ``run_forever()`` and close its event streams.

    Callers must set their own unblocking events (e.g. a hung ``serve()``'s wait event) before calling this. The
    stream close runs in a ``finally``: ``suppress(Exception)`` doesn't catch a ``CancelledError`` delivered while
    waiting for ``run_task``.
    """
    hassette.shutdown_event.set()
    try:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(run_task, timeout=WEBAPI_READY_TIMEOUT)
    finally:
        with contextlib.suppress(Exception):
            await cleanup_hassette_streams(hassette)


def bare_config(
    tmp_path: Path, port: int, *, config_overrides: Mapping[str, Any] | None = None, **web_api_overrides: Any
) -> HassetteConfig:
    """Config for a bare ``Hassette`` serving the web API on ``port`` with one quick-booting test app.

    ``web_api_overrides`` replace keys of the default ``web_api`` config below, and ``config_overrides``
    are passed through as further top-level config fields.
    """
    # house-lint: ignore-next[HSL002] - a module-level import makes pytest try to collect TestConfig as a test class
    from tests.conftest import TEST_APPS_PATH, TestConfig

    return TestConfig(
        data_dir=tmp_path / "data",
        # auth_enabled=False + a loopback host: tests hit /api/health with no credential, and auth
        # is on by default now that the default-deny middleware actually enforces it. Pinning host to
        # loopback alongside disabling auth matches the project's startup guard (a non-loopback host
        # with auth disabled refuses to start).
        web_api=WebApiConfig(
            **{"run": True, "port": port, "auth_enabled": False, "host": "127.0.0.1", **web_api_overrides}
        ),
        apps=AppsConfig.model_validate(
            {
                "directory": TEST_APPS_PATH,
                # my_app skips its on_initialize() body under pytest (checks PYTEST_VERSION),
                # so it bootstraps instantly without touching HA — unlike my_app_sync, which
                # would hit the real REST retry/backoff path and slow this test down.
                "my_app": {
                    "filename": "my_app.py",
                    "class_name": "MyApp",
                    "config": {"test_entity": "input_button.test", "instance_name": "unique_instance_name"},
                },
            }
        ),
        **(config_overrides or {}),
    )


def cut_off_home_assistant(hassette: Hassette) -> asyncio.Event:
    """Make a built ``Hassette``'s ``WebsocketService`` never connect, until the returned event is set.

    ``StateProxy.load_cache()`` is short-circuited (``hassette.api.get_states_raw`` raises
    immediately) instead of letting the real retry/backoff run against an unreachable HA —
    that boundary-level patch is the same pattern ``tests/integration/test_state_proxy.py``
    uses, and it keeps these tests fast and deterministic. ``WebsocketService.serve()`` is
    replaced with a coroutine that awaits the returned ``asyncio.Event``, so the connection
    state stays DISCONNECTED and ``has_ever_connected`` stays False until the caller sets it.
    """
    never_connects = asyncio.Event()

    async def hang_serve() -> None:
        await never_connects.wait()

    hassette.websocket_service.serve = hang_serve  # pyright: ignore[reportAttributeAccessIssue]
    hassette.api.get_states_raw = AsyncMock(side_effect=RuntimeError("HA unreachable in test"))
    return never_connects


@contextlib.asynccontextmanager
async def running_bare_hassette(
    tmp_path: Path,
    port: int,
    *,
    prepare: Callable[[Hassette], None] | None = None,
    config_overrides: Mapping[str, Any] | None = None,
    **web_api_overrides: Any,
) -> AsyncIterator[tuple[Hassette, "asyncio.Task[None]"]]:
    """Build a current ``Hassette`` without HA (``cut_off_home_assistant``), run it, and tear it down on exit.

    ``prepare`` runs on the built root before ``run_forever()`` starts, to patch collaborators.
    Yields the root and its ``run_forever()`` task.
    """
    config = bare_config(tmp_path, port, config_overrides=config_overrides, **web_api_overrides)
    # create_core's startup tasks would validate the manifests; this root skips them, as the harness does.
    config.set_validated_app_manifests()
    with hassette_context.use_hassette(lambda: Hassette(config)) as hassette:
        never_connects = cut_off_home_assistant(hassette)
        if prepare is not None:
            prepare(hassette)
        run_task = asyncio.create_task(hassette.run_forever())
        try:
            yield hassette, run_task
        finally:
            never_connects.set()
            await teardown_bare_hassette(hassette, run_task)


async def wait_for_web_api_ready(hassette: Hassette) -> None:
    """Wait until a bare Hassette's web API is ready, which is after every startup wave has started."""
    await wait_for(
        lambda: hassette._web_api_service is not None and hassette._web_api_service.is_ready(),  # coordinator-internal
        timeout=WEBAPI_READY_TIMEOUT,
        desc="WebApiService ready",
    )
