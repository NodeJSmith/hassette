"""The start, stop and reload requests waiting for an app pass, and what one pass takes from them."""

import asyncio
import typing
from dataclasses import dataclass, field
from enum import StrEnum

from hassette.exceptions import AppActionsClosedError

if typing.TYPE_CHECKING:
    from hassette.schemas.app_outcomes import AppReload, InstanceOutcome


class Action(StrEnum):
    """What a caller can ask for on an app or one of its instances."""

    START = "start"
    STOP = "stop"
    RELOAD = "reload"


@dataclass(eq=False)
class ActionRequest:
    """A start, stop or reload made by hand, waiting for the pass that serves it."""

    action: Action
    app_key: str
    instance_name: str | None
    """One instance, or ``None`` for the whole app."""
    result: "asyncio.Future[tuple[InstanceOutcome, ...]]"

    def covers(self, name: str) -> bool:
        """Whether the request targets the instance ``name``."""
        return self.instance_name is None or self.instance_name == name


def fail_future(future: "asyncio.Future[typing.Any]", exc: Exception) -> None:
    """Set ``exc`` on ``future`` and mark it retrieved, so asyncio doesn't warn when the caller is gone."""
    future.set_exception(exc)
    future.exception()


@dataclass
class PassWork:
    """What one pass was asked to do, besides comparing every app."""

    requests: dict[str, ActionRequest] = field(default_factory=dict)
    """At most one per app key: a second request for an app waits for the next pass."""
    refresh: "asyncio.Future[None] | None" = None
    """Set when the pass re-reads the config and app files; resolved when it ends."""
    reload: "asyncio.Future[tuple[AppReload, ...]] | None" = None
    """Set when the pass refreshes for a caller that wants to know what it did."""
    reload_all: bool = False
    """Whether that reload restarts every running or failed app, on new code even if no file changed."""
    rebootstrap: "asyncio.Future[None] | None" = None
    """Set when the pass repeats bootstrap on the manifests the registry already holds."""

    def fail(self, exc: Exception) -> None:
        """Give every caller still waiting ``exc``. A refresh's caller could do nothing with it, so that just ends."""
        requested = [request.result for request in self.requests.values()]
        for future in (*requested, self.reload, self.rebootstrap):
            if future is not None and not future.done():
                fail_future(future, exc)
        if self.refresh is not None and not self.refresh.done():
            self.refresh.set_result(None)


class PassQueue:
    """The work waiting for the next pass. Requests that arrive during a pass collect here."""

    def __init__(self) -> None:
        self.wake = asyncio.Event()
        """Set when there may be work: a request arrived, or bootstrap was released."""
        self.pass_running = False
        """Whether a pass is running, so an action queued now has to wait for it."""
        self._requests: dict[str, list[ActionRequest]] = {}
        self._refresh: asyncio.Future[None] | None = None
        self._reload: asyncio.Future[tuple[AppReload, ...]] | None = None
        self._reload_all = False
        self._rebootstrap: asyncio.Future[None] | None = None
        self._closed = False

    def add_action(
        self, action: Action, app_key: str, instance_name: str | None
    ) -> "asyncio.Future[tuple[InstanceOutcome, ...]]":
        """Queue an action and return its result.

        A repeat of the app's last waiting request shares that request's result. Anything else for an app that
        already has one waiting is served by a later pass, so requests for one app run in order.
        """
        self.require_open()
        waiting = self._requests.setdefault(app_key, [])
        if not waiting or (waiting[-1].action, waiting[-1].instance_name) != (action, instance_name):
            waiting.append(ActionRequest(action, app_key, instance_name, asyncio.get_running_loop().create_future()))
        self.wake.set()
        return waiting[-1].result

    def add_refresh(self) -> "asyncio.Future[None]":
        """Ask the next pass to re-read the config and app files."""
        self.require_open()
        self._refresh = self._refresh or asyncio.get_running_loop().create_future()
        self.wake.set()
        return self._refresh

    def add_reload(self, *, every_app: bool) -> "asyncio.Future[tuple[AppReload, ...]]":
        """Ask the next pass to refresh and report what it did, restarting every app if any caller asked for that.

        Callers waiting for the same pass share one result.
        """
        self.require_open()
        self._reload = self._reload or asyncio.get_running_loop().create_future()
        self._reload_all = self._reload_all or every_app
        self.wake.set()
        return self._reload

    def add_rebootstrap(self) -> "asyncio.Future[None]":
        """Ask the next pass to repeat bootstrap without re-reading the config."""
        self.require_open()
        self._rebootstrap = self._rebootstrap or asyncio.get_running_loop().create_future()
        self.wake.set()
        return self._rebootstrap

    def take(self) -> PassWork:
        """Remove and return the next pass's work: each app's oldest request, and everything else waiting."""
        work = PassWork(
            requests={app_key: waiting.pop(0) for app_key, waiting in self._requests.items()},
            refresh=self._refresh,
            reload=self._reload,
            reload_all=self._reload_all,
            rebootstrap=self._rebootstrap,
        )
        self._requests = {app_key: waiting for app_key, waiting in self._requests.items() if waiting}
        self._refresh = self._reload = self._rebootstrap = None
        self._reload_all = False
        if self._requests:
            self.wake.set()
        else:
            self.wake.clear()
        return work

    def require_open(self) -> None:
        """Raise ``AppActionsClosedError`` once no pass will run any more."""
        if self._closed:
            raise AppActionsClosedError("Hassette is shutting down, so apps can't be started, stopped or reloaded")

    def open(self) -> None:
        """Accept work again, for a service that was stopped and started."""
        self._closed = False

    def close(self) -> None:
        """Refuse new work and fail everything still waiting."""
        self._closed = True
        # A loop because each take hands out only one request per app.
        while any((self._requests, self._refresh, self._reload, self._rebootstrap)):
            self.take().fail(AppActionsClosedError("Hassette shut down before it got to this action"))
