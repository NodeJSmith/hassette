# --8<-- [start:failure_sink]
from collections.abc import Iterator
from contextlib import contextmanager

from hassette import App, Hassette
from hassette.resources.base import Resource

# One collected failure: the resource that owned the work, and its exception.
Failure = tuple[Resource, BaseException]


@contextmanager
def collect_failures(hassette: Hassette) -> Iterator[list[Failure]]:
    failures: list[Failure] = []

    def sink(owner: Resource, exc: BaseException) -> None:
        # Called synchronously, maybe during GC: append, nothing more.
        failures.append((owner, exc))

    previous = hassette.failure_sink
    hassette.failure_sink = sink
    try:
        yield failures
    finally:
        hassette.failure_sink = previous

    # Teardown: fail the test with the first collected failure.
    if failures:
        _owner, exc = failures[0]
        raise exc


async def run_app(app: App) -> None:
    # Every resource, an App included, holds its Hassette as `.hassette`.
    with collect_failures(app.hassette):
        try:
            await app.initialize()
        finally:
            # A failed initialize() doesn't shut the app down, so tasks it started would keep running.
            await app.shutdown()


# --8<-- [end:failure_sink]
