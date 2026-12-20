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
from typing import TYPE_CHECKING, Any, TypeVar
from unittest.mock import NonCallableMagicMock, create_autospec

from whenever import Instant, ZonedDateTime

from hassette.app.app import App
from hassette.app.utils import get_app_config_class
from hassette.models.states import BaseState
from hassette.resources.base import Resource
from hassette.state_manager import StateManager
from hassette.state_manager.state_manager import DomainStates
from hassette.testing.app_harness import (
    AppFailureCollector,
    make_hermetic_config,
    seed_store,
    start_harness,
    synthesize_manifest,
)

if TYPE_CHECKING:
    from hassette.conversion import StateRegistry

AppType = TypeVar("AppType", bound=App)

DOUBLED_CHILDREN = ("api", "bus", "scheduler", "states", "integration")
"""The app's framework collaborators ``make_app`` replaces with doubles."""

DOMAIN_PROPERTIES = frozenset(
    name
    for name, member in vars(StateManager).items()
    if isinstance(member, property) and "DomainStates" in str(getattr(member.fget, "__annotations__", {}).get("return"))
)
"""``StateManager`` properties that return a ``DomainStates`` (``numeric_sensor`` and the like)."""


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

    Failures: a task the app spawned that raised, and wasn't awaited, fails the test when the block exits, as under
    ``AppTestHarness``.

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
    failures = AppFailureCollector("make_app")
    try:
        app = await build_app(failures, app_cls, config, tmp_path=tmp_path, store=store, start=start, timezone=timezone)
    except BaseException as exc:
        await failures.unwind(exc)
        raise
    try:
        yield app
    except BaseException as exc:
        await failures.finish(exc)
        raise
    await failures.finish(None)


async def build_app(
    failures: AppFailureCollector,
    app_cls: type[AppType],
    config: Mapping[str, Any],
    *,
    tmp_path: Path | None,
    store: Mapping[str, Any] | None,
    start: Instant | ZonedDateTime | None,
    timezone: str | None,
) -> AppType:
    """Start the root, build the app on it, open its store and swap in the doubles; teardown goes on ``failures``."""
    harness = await start_harness(failures, tmp_path=tmp_path, start=start, timezone=timezone)

    config_dict = dict(config)
    manifest = synthesize_manifest(app_cls, config_dict.get("instance_name"))
    app_config = make_hermetic_config(app_cls, get_app_config_class(app_cls), config_dict)
    # As under AppFactory, the app has no parent and isn't one of the root's children, so the root never starts it.
    app = app_cls(harness.hassette, app_config=app_config, app_key=manifest.app_key, app_manifest=manifest)

    if store:
        await seed_store(app.store.db_path, app.store.default_ttl, store)
    await app.store.initialize()
    failures.exit_stack.push_async_callback(app.store.close)

    # Its own reference: the test may reassign app.task_bucket, but these are the tasks the app spawned.
    bucket = app.task_bucket
    failures.exit_stack.push_async_callback(bucket.cancel_all)

    for name in DOUBLED_CHILDREN:
        real = getattr(app, name)
        double = StatesDouble(real) if isinstance(real, StateManager) else autospec_child(real)
        setattr(app, name, double)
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
    """Double for ``app.states``: an autospec of ``StateManager`` plus its dynamic domain access.

    ``states.light`` (any domain the state registry knows) and ``states[MyState]`` each return an autospec of
    ``DomainStates``, the same one on every access, so ``app.states.light.get.return_value = ...`` sticks. An
    unknown domain raises ``AttributeError``, as on the real ``StateManager``. Every other attribute is the
    ``StateManager`` autospec's.
    """

    def __init__(self, real: StateManager) -> None:
        """Wrap a fresh autospec of ``StateManager``; ``real``'s root supplies the state registry."""
        self._mock = create_autospec(StateManager, instance=True)
        self._registry: StateRegistry = real.hassette.state_registry
        self._domains: dict[str, NonCallableMagicMock] = {}
        self._models: dict[type[BaseState], NonCallableMagicMock] = {}

    def __getattr__(self, name: str) -> Any:
        if name in self._domains:
            return self._domains[name]
        if name in DOMAIN_PROPERTIES:
            return self._domains.setdefault(name, create_autospec(DomainStates, instance=True))
        with contextlib.suppress(AttributeError):
            return getattr(self._mock, name)
        if name.startswith("_") or self._registry.resolve(domain=name) is None:
            raise AttributeError(f"'StateManager' object has no attribute {name!r}")
        return self._domains.setdefault(name, create_autospec(DomainStates, instance=True))

    def __getitem__(self, model: type[BaseState]) -> NonCallableMagicMock:
        if not (isinstance(model, type) and issubclass(model, BaseState)):
            raise TypeError(f"Expected a subclass of BaseState, got {model!r}")
        return self._models.setdefault(model, create_autospec(DomainStates, instance=True))
