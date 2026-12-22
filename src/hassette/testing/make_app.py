"""``make_app`` — build an app for a unit test, with doubles for its framework collaborators and no lifecycle.

Typical usage::

    async with make_app(MotionLights, {"instance_name": "motion_lights"}) as app:
        await app.on_motion(event)
        app.api.turn_on.assert_awaited_once_with("light.kitchen")

Use it to test one app method. ``AppTestHarness`` runs the app's whole lifecycle against a working
``Bus``, ``Scheduler`` and state cache; ``make_app`` runs none of it.
"""

import contextlib
import inspect
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import NonCallableMagicMock, create_autospec, seal

from whenever import Instant, ZonedDateTime

from hassette.models.states import BaseState
from hassette.resources.base import Resource
from hassette.state_manager import StateManager
from hassette.state_manager.state_manager import DomainStates
from hassette.testing.app_harness import (
    AppTestScope,
    AppType,
    construct_app,
    start_harness,
)

if TYPE_CHECKING:
    from hassette.api import Api
    from hassette.bus import Bus
    from hassette.integration import Integration
    from hassette.scheduler import Scheduler


@contextlib.asynccontextmanager
async def make_app(
    app_cls: type[AppType],
    config: Mapping[str, Any],
    *,
    tmp_path: Path | None = None,
    store: Mapping[str, Any] | None = None,
    start_time: Instant | ZonedDateTime | None = None,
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
    reads a clock frozen at ``start_time``.

    ``on_initialize`` never runs on its own and nothing is started. Don't call the app's ``start`` or ``shutdown``:
    they act on the app's real, unstarted children, not the doubles. Call ``on_initialize`` or ``on_shutdown``
    directly to test that hook against the doubles, or use ``AppTestHarness`` for lifecycle behavior.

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
        tmp_path: Directory for the app's data, including its store; the app reads it as
            ``self.hassette.config.data_dir``. The caller owns it. Defaults to a temp directory removed when the
            block exits.
        store: Values written into the app's store before the block runs, read back as JSON, as in production.
        start_time: The instant ``app.now()`` returns. Defaults to the current wall time.
        timezone: IANA timezone for the instance. Defaults to the system timezone.

    Yields:
        The app, typed as ``app_cls``.

    Raises:
        AppConfigurationError: ``config`` fails validation, or has no valid ``instance_name``.
    """
    scope = AppTestScope("make_app")
    try:
        app = await build_app(
            scope, app_cls, config, tmp_path=tmp_path, store=store, start_time=start_time, timezone=timezone
        )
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
    start_time: Instant | ZonedDateTime | None,
    timezone: str | None,
) -> AppType:
    """Start the root, build the app on it, open its store and swap in the doubles; teardown goes on ``scope``."""
    harness = await start_harness(scope, tmp_path=tmp_path, start_time=start_time, timezone=timezone)

    app = await construct_app(harness, app_cls, config, store=store)
    await app.store.initialize()
    scope.exit_stack.push_async_callback(app.store.close)

    # Pushed after the store's close so it runs first (LIFO): a cancelled task can't write to a closed store.
    # Its own reference: the test may reassign app.task_bucket, but these are the tasks the app spawned.
    bucket = app.task_bucket
    scope.exit_stack.push_async_callback(bucket.cancel_all)

    app.api = cast("Api", ResourceDouble(app.api))
    app.bus = cast("Bus", ResourceDouble(app.bus))
    app.scheduler = cast("Scheduler", ResourceDouble(app.scheduler))
    app.integration = cast("Integration", ResourceDouble(app.integration))
    app.states = cast("StateManager", StatesDouble(app.states))
    return app


class ResourceDouble(NonCallableMagicMock):
    """Double for one of an app's framework children: a mock specced on the real resource's class.

    Each attribute is built on first access and kept, so ``app.api.get_state.return_value = ...`` sticks. A class
    attribute gets exactly what ``create_autospec(type(real), instance=True)`` would give it (a signature-checked
    method, an ``AsyncMock`` for an ``async def``), and a child resource ``real`` holds in a public attribute
    (``api.helpers``, every ``.sync`` facade) gets its own ``ResourceDouble``, walked from ``real`` so the set can't
    drift. Any other name raises ``AttributeError``. Building every method's autospec up front was most of a block's
    cost, and a test touches two or three of them (``nox -s benchmarks`` times a block).

    Every attribute built is a child of this mock, so ``mock_calls`` and ``reset_mock`` reach it; one not built yet
    has nothing to record or reset.
    """

    def __init__(self, real: Resource) -> None:  # pyright: ignore[reportInconsistentConstructor]
        """Spec the mock on ``real``'s class; ``real`` answers which attributes hold child resources."""
        super().__init__(spec=type(real))
        self._real = real

    def __getattr__(self, name: str) -> Any:
        # Only names not built yet land here: attach_mock keeps each double as an instance attribute. Mock internals
        # and dunders go to the base class, as does every lookup NonCallableMagicMock.__init__ makes before _real
        # is set, and a name mock already tracks (a ``del`` leaves a marker there, so the name stays deleted).
        if name.startswith(("__", "_mock_")) or "_real" not in self.__dict__ or name in self._mock_children:
            return super().__getattr__(name)
        double = self.build_double(name)
        if double is None:
            return super().__getattr__(name)
        # seal() reads every spec name. On a sealed mock, attach_mock's setattr looks the unbuilt name up again,
        # which would land back here, so the attach runs unsealed.
        sealed, self._mock_sealed = self._mock_sealed, False
        try:
            self.attach_mock(double, name)
        finally:
            self._mock_sealed = sealed
        # seal() only reaches names in dir(), which leaves out child resources (.sync, .helpers) and domains not
        # built yet; a double built after its parent was sealed is sealed here instead.
        if sealed:
            seal(double)
        return double

    def build_double(self, name: str) -> Any:
        """A new double for ``real.<name>``, or None when the real resource has no such attribute."""
        return build_attribute_double(self._real, name)


def build_attribute_double(real: Resource, name: str) -> Any:
    """A new double for ``real.<name>``, or None when ``real``'s class has no such attribute."""
    value = vars(real).get(name)
    if isinstance(value, Resource) and not name.startswith("_") and any(value is child for child in real.children):
        return ResourceDouble(value)
    cls = type(real)
    try:
        member = inspect.getattr_static(cls, name)
    except AttributeError:
        return None
    # create_autospec(cls) builds a double for every method, the cost this class exists to avoid. Autospeccing a
    # stand-in class that holds only this member, taken unbound from the real class, builds the same double the full
    # autospec would (self skipped, AsyncMock for an async def). The stand-in keeps the class name for mock reprs.
    one_member_cls = type(cls.__name__, (), {name: member})
    return getattr(create_autospec(one_member_cls, instance=True), name)


class StatesDouble(ResourceDouble):
    """Double for ``app.states``: a mock specced on ``StateManager`` that also serves its domain access.

    It is a real mock, so the mock API (``mock_calls``, ``assert_not_called``, ``reset_mock``), ``copy.copy`` and
    ``isinstance(app.states, StateManager)`` work, and the container protocols follow the spec: ``LightState in
    app.states`` is False and iteration is empty until you set ``app.states.__contains__.return_value`` or
    ``app.states.__iter__.return_value``. ``StateManager``'s own methods keep their signatures (``is_home("a", "b")``
    raises ``TypeError``).

    ``states.light``, ``states.numeric_sensor`` and ``states[MyState]`` each return an autospec of ``DomainStates``,
    the same one on every access, so ``app.states.light.get.return_value = ...`` sticks. A domain double is built on
    first access, because building all of them up front costs about 220 ms per test; ``reset_mock`` reaches every one
    handed out.

    Which names are domains, and which raise, is decided by the app's real (unstarted) ``StateManager``: an unknown
    domain raises ``AttributeError`` and a non-state class raises ``TypeError``, as in production, with no copy of its
    rules here. Private names are never domains.
    """

    _real: StateManager

    def __init__(self, real: StateManager) -> None:  # pyright: ignore[reportInconsistentConstructor]
        """Spec the mock on ``StateManager``; ``real`` answers which names are domains."""
        super().__init__(real)
        self._models: dict[type[BaseState], NonCallableMagicMock] = {}
        self.__getitem__.side_effect = self.model_states

    def build_double(self, name: str) -> Any:
        """A ``DomainStates`` double when the real manager treats ``name`` as a domain, else ``StateManager``'s own."""
        # Domains first: numeric_sensor is a StateManager property, which the base class would autospec as a property.
        if not name.startswith("_") and self.is_domain(name):
            return create_autospec(DomainStates, instance=True)
        return super().build_double(name)

    def is_domain(self, name: str) -> bool:
        """Whether the real manager treats ``name`` as a domain accessor."""
        try:
            return isinstance(getattr(self._real, name), DomainStates)
        except AttributeError:
            return False

    def model_states(self, model: type[BaseState]) -> NonCallableMagicMock:
        """The one ``DomainStates`` double for ``model``; the real manager rejects a class that isn't a state."""
        if model not in self._models:
            self._real[model]  # raises TypeError for a class that isn't a BaseState subclass
            self._models[model] = create_autospec(DomainStates, instance=True)
            if self._mock_sealed:  # not a mock child, so the sealing in __getattr__ doesn't reach it
                seal(self._models[model])
        return self._models[model]

    def reset_mock(self, *args: Any, **kwargs: Any) -> None:
        """Reset this mock, its domain doubles, and the model doubles handed out so far."""
        super().reset_mock(*args, **kwargs)
        # A return_value or side_effect reset clears __getitem__'s side_effect too, which serves states[Model].
        self.__getitem__.side_effect = self.model_states
        for double in self._models.values():
            double.reset_mock(**kwargs)
