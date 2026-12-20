"""``make_app`` — build an app for a unit test, with doubles for its framework collaborators and no lifecycle.

Typical usage::

    async with make_app(MotionLights, {"instance_name": "motion_lights"}) as app:
        await app.on_motion(event)
        app.api.turn_on.assert_awaited_once_with("light.kitchen")

Use it to test one app method. ``AppTestHarness`` runs the app's whole lifecycle against a working
``Bus``, ``Scheduler`` and state cache; ``make_app`` runs none of it.
"""

import contextlib
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any, TypeVar, cast
from unittest.mock import NonCallableMagicMock, create_autospec

from whenever import Instant, ZonedDateTime

from hassette.app.app import App
from hassette.models.states import BaseState
from hassette.resources.base import Resource
from hassette.state_manager import StateManager
from hassette.state_manager.state_manager import DomainStates
from hassette.testing.app_harness import (
    AppTestScope,
    construct_app,
    start_harness,
)

AppType = TypeVar("AppType", bound=App)


@contextlib.asynccontextmanager
async def make_app(
    app_cls: type[AppType],
    config: Mapping[str, Any],
    *,
    tmp_path: Path | None = None,
    store: Mapping[str, Any] | None = None,
    start: Instant | ZonedDateTime | None = None,
    timezone: str | None = None,
) -> AsyncIterator[AppType]:
    """Build an instance of ``app_cls`` for a unit test, without running its lifecycle.

    The app is built by its own ``__init__`` on a running, offline test root, then its ``api``, ``bus``,
    ``scheduler``, ``states`` and ``integration`` are replaced with autospecced mocks of the real classes:
    calling a method the real class doesn't have, or with arguments it rejects, raises. Configure or assert on
    them with ``unittest.mock`` (``app.api.get_entity.return_value = ...``,
    ``app.api.call_service.assert_awaited_once_with(...)``), or assign your own double to the attribute.

    Real, not doubled: ``app.logger`` (assert with pytest's ``caplog``), ``app.store`` (a real store on disk,
    open for the block), and ``app.task_bucket`` (``spawn`` and ``run_in_thread`` run their work). ``app.now()``
    reads a clock frozen at ``start``.

    ``on_initialize`` never runs and nothing is started. Don't call the app's ``start``, ``shutdown`` or
    ``cleanup``: they act on the app's real, unstarted children, not the doubles. Call ``on_shutdown`` directly to
    test it, or use ``AppTestHarness`` for lifecycle behavior.

    Failures: a task the app spawned that raised fails the test when the block exits, as under ``AppTestHarness``,
    provided nothing still holds a reference to it. A failed task the app or the test still holds
    (``self._task = spawn(...)``) isn't reported; await it to see its failure. A task that ignores cancellation is
    still running after the block, with a warning logged naming it.

    One block at a time: ``hassette.utils.date_utils.now()`` and the instance timezone read the newest open block's
    root, so overlapping blocks (two ``make_app`` blocks, or ``make_app`` inside an ``AppTestHarness`` block) see
    the wrong clock. ``app.now()`` always reads its own.

    Args:
        app_cls: The App subclass to build.
        config: Config values validated against the app's config class. Must set ``instance_name``.
        tmp_path: Directory for the app's data, including its store. The caller owns it. Defaults to a temp
            directory removed when the block exits.
        store: Values written into the app's store before the block runs, read back as JSON, as in production.
        start: The instant ``app.now()`` returns. Defaults to the current wall time.
        timezone: IANA timezone for the instance. Defaults to the system timezone.

    Yields:
        The app, typed as ``app_cls``.

    Raises:
        AppConfigurationError: ``config`` fails validation, or has no valid ``instance_name``.
    """
    scope = AppTestScope("make_app")
    try:
        app = await build_app(scope, app_cls, config, tmp_path=tmp_path, store=store, start=start, timezone=timezone)
    except BaseException as exc:
        await scope.unwind(exc)
        raise
    try:
        yield app
    except BaseException as exc:
        await scope.finish(exc)
        raise
    await scope.finish(None)


async def build_app(
    scope: AppTestScope,
    app_cls: type[AppType],
    config: Mapping[str, Any],
    *,
    tmp_path: Path | None,
    store: Mapping[str, Any] | None,
    start: Instant | ZonedDateTime | None,
    timezone: str | None,
) -> AppType:
    """Start the root, build the app on it, open its store and swap in the doubles; teardown goes on ``scope``."""
    harness = await start_harness(scope, tmp_path=tmp_path, start=start, timezone=timezone)

    app = await construct_app(harness, app_cls, config, store=store)
    await app.store.initialize()
    scope.exit_stack.push_async_callback(app.store.close)

    # Pushed after the store's close so it runs first (LIFO): a cancelled task can't write to a closed store.
    # Its own reference: the test may reassign app.task_bucket, but these are the tasks the app spawned.
    bucket = app.task_bucket
    scope.exit_stack.push_async_callback(bucket.cancel_all)

    app.api = autospec_child(app.api)
    app.bus = autospec_child(app.bus)
    app.scheduler = autospec_child(app.scheduler)
    app.integration = autospec_child(app.integration)
    app.states = cast("StateManager", StatesDouble(app.states))
    return app


def autospec_child(real: Resource) -> Any:
    """An autospec of ``real``'s class, plus autospecs of the child resources it holds as public attributes.

    ``create_autospec`` sees only class attributes, so a child built in ``__init__`` (``api.helpers``, every
    ``.sync`` facade) is missing from it; this adds each one, walked from ``real`` itself so the set can't drift.
    """
    double = create_autospec(type(real), instance=True)
    for attr, value in vars(real).items():
        if not attr.startswith("_") and any(value is child for child in real.children):
            setattr(double, attr, autospec_child(value))
    return double


class StatesDouble:
    """Double for ``app.states``: an autospec of ``StateManager`` plus its domain access.

    ``states.light``, ``states.numeric_sensor`` and ``states[MyState]`` each return an autospec of ``DomainStates``,
    the same one on every access, so ``app.states.light.get.return_value = ...`` sticks. Every other attribute is
    the ``StateManager`` autospec's, the mock API (``mock_calls``, ``assert_not_called``) included, and
    ``reset_mock`` also resets the domain doubles.

    Which names are domains, and which raise, is decided by the app's real (unstarted) ``StateManager``: an unknown
    domain raises ``AttributeError`` and a non-state class raises ``TypeError``, as in production, with no copy
    of its rules here. It isn't an instance of ``StateManager``, and private names always raise ``AttributeError``.
    """

    def __init__(self, real: StateManager) -> None:
        """Wrap a fresh autospec of ``StateManager``; ``real`` answers which names are domains."""
        self._real = real
        self._mock = create_autospec(StateManager, instance=True)
        self._domains: dict[str, NonCallableMagicMock] = {}
        self._models: dict[type[BaseState], NonCallableMagicMock] = {}

    def __getattr__(self, name: str) -> Any:
        # Private names are never domains, and looking one up before __init__ has run (copy, pickle) would recurse.
        if name.startswith("_"):
            raise AttributeError(name)
        if name in self._domains:
            return self._domains[name]
        try:
            is_domain = isinstance(getattr(self._real, name), DomainStates)
        except AttributeError:
            # The real manager rejects an unknown domain, and also the mock API (mock_calls, assert_not_called).
            if not hasattr(self._mock, name):
                raise
            is_domain = False
        if is_domain:
            self._domains[name] = create_autospec(DomainStates, instance=True)
            return self._domains[name]
        return getattr(self._mock, name)

    def __getitem__(self, model: type[BaseState]) -> NonCallableMagicMock:
        if model not in self._models:
            self._real[model]  # raises TypeError for a class that isn't a BaseState subclass
            self._models[model] = create_autospec(DomainStates, instance=True)
        return self._models[model]

    def reset_mock(self, **kwargs: Any) -> None:
        """Reset the ``StateManager`` autospec and every domain double handed out so far."""
        self._mock.reset_mock(**kwargs)
        for double in (*self._domains.values(), *self._models.values()):
            double.reset_mock(**kwargs)
