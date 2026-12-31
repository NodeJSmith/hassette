"""Pytest plugin: track closeable resource lifecycle.

Monkeypatches resource constructors and close/shutdown methods to record which
test created each resource and whether it was properly cleaned up. Reports
unclosed resources at session end with creation context (test name + stack).

Tracked resource types:
- EventStreamService (anyio memory streams, from ``open_streams()``)
- MemoryObjectReceiveStream.clone() (cloned streams passed to BusService)
- aiosqlite.Connection (database connections)
- aiohttp.ClientSession (HTTP sessions for REST API and WebSocket)
- ThreadPoolExecutor (sync executor thread pools)

Quiet on clean runs. A leak prints a report and fails the session, even when every test passed.

xdist-aware: each worker sends its results to the controller through ``config.workeroutput``, and
the controller merges and reports them in pytest_sessionfinish. A worker that crashes sends
nothing, but the crash already fails the run.

For local debugging, HASSETTE_RESOURCE_TRACKER_REPORT_ONLY=1 prints the report without failing the
session, and HASSETTE_DISABLE_RESOURCE_TRACKER=1 turns tracking off.
"""

import os
import traceback
import typing
from concurrent.futures import ThreadPoolExecutor

import aiohttp
import aiosqlite
import pytest
from anyio.streams.memory import MemoryObjectReceiveStream

from hassette.core.event_stream_service import EventStreamService

# Frames of caller context to capture in creation stacks.
_STACK_CONTEXT_FRAMES = 6

DISABLE_ENV_VAR = "HASSETTE_DISABLE_RESOURCE_TRACKER"
REPORT_ONLY_ENV_VAR = "HASSETTE_RESOURCE_TRACKER_REPORT_ONLY"

# Key holding a worker's results in its config.workeroutput.
WORKER_OUTPUT_KEY = "hassette_resource_tracker"


class _TrackedResource:
    __slots__ = ("closed", "creation_stack", "kind", "obj", "obj_id", "test_name")

    def __init__(self, kind: str, obj_id: int, test_name: str, creation_stack: str, obj: object) -> None:
        self.kind = kind
        self.obj_id = obj_id
        self.test_name = test_name
        self.creation_stack = creation_stack
        self.closed = False
        # Strong ref prevents id() reuse while the resource is tracked as open.
        self.obj: object | None = obj

    def to_dict(self) -> dict[str, typing.Any]:
        return {
            "kind": self.kind,
            "test_name": self.test_name,
            "creation_stack": self.creation_stack,
            "closed": self.closed,
        }


class ResourceTracker:
    def __init__(self) -> None:
        self.resources: dict[int, _TrackedResource] = {}
        self._original_ess_open: typing.Any = None
        self._original_ess_close: typing.Any = None
        self._original_recv_clone: typing.Any = None
        self._original_recv_aclose: typing.Any = None
        self._original_aiosqlite_connect: typing.Any = None
        self._original_aiosqlite_close: typing.Any = None
        self._original_aiosqlite_stop: typing.Any = None
        self._original_aiohttp_init: typing.Any = None
        self._original_aiohttp_close: typing.Any = None
        self._original_executor_init: typing.Any = None
        self._original_executor_shutdown: typing.Any = None

    def _current_test(self) -> str:
        return os.environ.get("PYTEST_CURRENT_TEST", "<unknown>")

    def _stack(self) -> str:
        frames = traceback.extract_stack()
        # Drop the 3 innermost frames (this method, record_creation, and the monkeypatch wrapper).
        relevant = frames[:-3][-_STACK_CONTEXT_FRAMES:]
        return "".join(traceback.format_list(relevant))

    def record_creation(self, kind: str, obj: object) -> None:
        obj_id = id(obj)
        self.resources[obj_id] = _TrackedResource(
            kind=kind,
            obj_id=obj_id,
            test_name=self._current_test(),
            creation_stack=self._stack(),
            obj=obj,
        )

    def record_close(self, kind: str, obj: object) -> None:
        obj_id = id(obj)
        if obj_id in self.resources:
            self.resources[obj_id].closed = True
            self.resources[obj_id].obj = None

    def install_patches(self) -> None:
        self._patch_event_stream_service()
        self._patch_recv_stream_clone()
        self._patch_aiosqlite()
        self._patch_aiohttp()
        self._patch_thread_pool_executor()

    def remove_patches(self) -> None:
        self._unpatch_event_stream_service()
        self._unpatch_recv_stream_clone()
        self._unpatch_aiosqlite()
        self._unpatch_aiohttp()
        self._unpatch_thread_pool_executor()

    def _patch_event_stream_service(self) -> None:
        self._original_ess_open = EventStreamService.open_streams
        self._original_ess_close = EventStreamService.close_streams

        original_open = self._original_ess_open
        original_close = self._original_ess_close

        # The streams exist only from open_streams() (a built root that never runs holds none), so that is the
        # creation to track; a repeated open is a no-op and isn't recorded again.
        def patched_open(self_ess: typing.Any) -> None:
            was_open = self_ess._streams is not None
            original_open(self_ess)
            if not was_open:
                self.record_creation("EventStreamService", self_ess)

        async def patched_close(self_ess: typing.Any) -> None:
            await original_close(self_ess)
            self.record_close("EventStreamService", self_ess)

        EventStreamService.open_streams = patched_open  # pyright: ignore[reportAttributeAccessIssue]
        EventStreamService.close_streams = patched_close  # pyright: ignore[reportAttributeAccessIssue]

    def _unpatch_event_stream_service(self) -> None:
        if self._original_ess_open is not None:
            EventStreamService.open_streams = self._original_ess_open  # pyright: ignore[reportAttributeAccessIssue]
        if self._original_ess_close is not None:
            EventStreamService.close_streams = self._original_ess_close  # pyright: ignore[reportAttributeAccessIssue]

    def _patch_recv_stream_clone(self) -> None:
        self._original_recv_clone = MemoryObjectReceiveStream.clone
        self._original_recv_aclose = MemoryObjectReceiveStream.aclose

        original_clone = self._original_recv_clone
        original_aclose = self._original_recv_aclose

        def patched_clone(self_stream: typing.Any) -> MemoryObjectReceiveStream:  # pyright: ignore[reportReturnType]
            cloned = original_clone(self_stream)
            self.record_creation("MemoryObjectReceiveStream.clone", cloned)
            return cloned

        async def patched_aclose(self_stream: typing.Any) -> None:
            await original_aclose(self_stream)
            self.record_close("MemoryObjectReceiveStream.clone", self_stream)

        MemoryObjectReceiveStream.clone = patched_clone  # pyright: ignore[reportAttributeAccessIssue]
        MemoryObjectReceiveStream.aclose = patched_aclose  # pyright: ignore[reportAttributeAccessIssue]

    def _unpatch_recv_stream_clone(self) -> None:
        if self._original_recv_clone is not None:
            MemoryObjectReceiveStream.clone = self._original_recv_clone  # pyright: ignore[reportAttributeAccessIssue]
        if self._original_recv_aclose is not None:
            MemoryObjectReceiveStream.aclose = self._original_recv_aclose  # pyright: ignore[reportAttributeAccessIssue]

    def _patch_aiosqlite(self) -> None:
        self._original_aiosqlite_connect = aiosqlite.connect
        self._original_aiosqlite_close = aiosqlite.Connection.close
        self._original_aiosqlite_stop = aiosqlite.Connection.stop

        original_connect = self._original_aiosqlite_connect
        original_close = self._original_aiosqlite_close
        original_stop = self._original_aiosqlite_stop

        def patched_connect(database: typing.Any, **kwargs: typing.Any) -> aiosqlite.Connection:
            conn = original_connect(database, **kwargs)
            self.record_creation("aiosqlite.Connection", conn)
            return conn

        async def patched_close(self_conn: typing.Any) -> None:
            await original_close(self_conn)
            self.record_close("aiosqlite.Connection", self_conn)

        def patched_stop(self_conn: typing.Any) -> typing.Any:
            # Connection.stop() is the synchronous counterpart to close() -- used on force-terminal
            # paths that cannot await anything (see App._force_terminal()). It stops the connection's
            # background thread just as validly as close(), so it must also count as closed here;
            # otherwise every force-terminated connection would falsely report as leaked.
            result = original_stop(self_conn)
            self.record_close("aiosqlite.Connection", self_conn)
            return result

        aiosqlite.connect = patched_connect  # pyright: ignore[reportAttributeAccessIssue]
        aiosqlite.Connection.close = patched_close  # pyright: ignore[reportAttributeAccessIssue]
        aiosqlite.Connection.stop = patched_stop  # pyright: ignore[reportAttributeAccessIssue]

    def _unpatch_aiosqlite(self) -> None:
        if self._original_aiosqlite_connect is not None:
            aiosqlite.connect = self._original_aiosqlite_connect  # pyright: ignore[reportAttributeAccessIssue]
        if self._original_aiosqlite_close is not None:
            aiosqlite.Connection.close = self._original_aiosqlite_close  # pyright: ignore[reportAttributeAccessIssue]
        if self._original_aiosqlite_stop is not None:
            aiosqlite.Connection.stop = self._original_aiosqlite_stop  # pyright: ignore[reportAttributeAccessIssue]

    def _patch_aiohttp(self) -> None:
        self._original_aiohttp_init = aiohttp.ClientSession.__init__
        self._original_aiohttp_close = aiohttp.ClientSession.close

        original_init = self._original_aiohttp_init
        original_close = self._original_aiohttp_close

        def patched_init(self_session: typing.Any, *args: typing.Any, **kwargs: typing.Any) -> None:
            original_init(self_session, *args, **kwargs)
            self.record_creation("aiohttp.ClientSession", self_session)

        async def patched_close(self_session: typing.Any) -> None:
            await original_close(self_session)
            self.record_close("aiohttp.ClientSession", self_session)

        aiohttp.ClientSession.__init__ = patched_init  # pyright: ignore[reportAttributeAccessIssue]
        aiohttp.ClientSession.close = patched_close  # pyright: ignore[reportAttributeAccessIssue]

    def _unpatch_aiohttp(self) -> None:
        if self._original_aiohttp_init is not None:
            aiohttp.ClientSession.__init__ = self._original_aiohttp_init  # pyright: ignore[reportAttributeAccessIssue]
        if self._original_aiohttp_close is not None:
            aiohttp.ClientSession.close = self._original_aiohttp_close  # pyright: ignore[reportAttributeAccessIssue]

    def _patch_thread_pool_executor(self) -> None:
        self._original_executor_init = ThreadPoolExecutor.__init__
        self._original_executor_shutdown = ThreadPoolExecutor.shutdown

        original_init = self._original_executor_init
        original_shutdown = self._original_executor_shutdown

        def patched_init(self_executor: typing.Any, *args: typing.Any, **kwargs: typing.Any) -> None:
            original_init(self_executor, *args, **kwargs)
            self.record_creation("ThreadPoolExecutor", self_executor)

        def patched_shutdown(self_executor: typing.Any, *args: typing.Any, **kwargs: typing.Any) -> None:
            original_shutdown(self_executor, *args, **kwargs)
            self.record_close("ThreadPoolExecutor", self_executor)

        ThreadPoolExecutor.__init__ = patched_init  # pyright: ignore[reportAttributeAccessIssue]
        ThreadPoolExecutor.shutdown = patched_shutdown  # pyright: ignore[reportAttributeAccessIssue]

    def _unpatch_thread_pool_executor(self) -> None:
        if self._original_executor_init is not None:
            ThreadPoolExecutor.__init__ = self._original_executor_init  # pyright: ignore[reportAttributeAccessIssue]
        if self._original_executor_shutdown is not None:
            ThreadPoolExecutor.shutdown = self._original_executor_shutdown  # pyright: ignore[reportAttributeAccessIssue]

    def unclosed(self) -> list[_TrackedResource]:
        return [r for r in self.resources.values() if not r.closed]

    def results(self) -> dict[str, typing.Any]:
        """The counts and unclosed resources, in the plain types xdist can send between processes."""
        unclosed = self.unclosed()
        return {
            "total": len(self.resources),
            "closed": len(self.resources) - len(unclosed),
            "unclosed": [r.to_dict() for r in unclosed],
        }


# The session's tracker, alive between pytest_sessionstart and pytest_sessionfinish.
_tracker: ResourceTracker | None = None

# Results received from finished xdist workers. Only the controller fills this.
_worker_results: list[dict[str, typing.Any]] = []


def format_report(results: list[dict[str, typing.Any]]) -> str:
    total = sum(r["total"] for r in results)
    closed = sum(r["closed"] for r in results)
    all_unclosed: list[dict[str, typing.Any]] = []
    for r in results:
        all_unclosed.extend(r["unclosed"])

    if not all_unclosed:
        return ""

    by_test: dict[str, list[dict[str, typing.Any]]] = {}
    for u in all_unclosed:
        by_test.setdefault(u["test_name"], []).append(u)

    lines = [
        "",
        "=" * 80,
        "RESOURCE LEAK REPORT",
        "=" * 80,
        f"Total tracked: {total}  |  Closed: {closed}  |  UNCLOSED: {len(all_unclosed)}",
        "",
        "-" * 80,
    ]

    for test_name, resources in sorted(by_test.items()):
        lines.append(f"\n  {test_name}")
        for r in resources:
            lines.append(f"    [{r['kind']}]")
            lines.extend(f"      {stack_line}" for stack_line in r["creation_stack"].strip().splitlines())

    lines.extend(["", "=" * 80, ""])
    return "\n".join(lines)


def pytest_sessionstart(session: pytest.Session) -> None:  # noqa: ARG001
    global _tracker
    if os.environ.get(DISABLE_ENV_VAR):
        return
    _worker_results.clear()
    _tracker = ResourceTracker()
    _tracker.install_patches()


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: typing.Any, error: object | None) -> None:  # noqa: ARG001
    """Collect a finished worker's results on the xdist controller."""
    # pop, not get: xdist calls this hook twice for a worker whose session was interrupted.
    results = getattr(node, "workeroutput", {}).pop(WORKER_OUTPUT_KEY, None)
    if results is not None:
        _worker_results.append(results)


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    # Read here rather than in a session fixture's teardown: fixtures other plugins pull in ahead
    # of the tracker (e.g. the e2e live_server) tear down later, so a fixture would look too early
    # and report their resources as unclosed. By sessionfinish they're torn down, except
    # after an interrupt, when pytest's own sessionfinish hook does it: trylast runs this one after that.
    global _tracker
    if _tracker is None:
        return
    _tracker.remove_patches()
    results = _tracker.results()
    _tracker = None

    worker_output = getattr(session.config, "workeroutput", None)
    if worker_output is not None:
        worker_output[WORKER_OUTPUT_KEY] = results
        return

    report = format_report([results, *_worker_results])
    if not report:
        return
    print(report)
    if os.environ.get(REPORT_ONLY_ENV_VAR):
        return
    print(f"Unclosed resources fail the session. Set {REPORT_ONLY_ENV_VAR}=1 to only report them.")
    # pytest exits with session.exitstatus, read after this hook. A run that already failed keeps its own status.
    if exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
