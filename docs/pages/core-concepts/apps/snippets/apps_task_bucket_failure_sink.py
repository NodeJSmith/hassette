from collections.abc import Iterator
from contextlib import contextmanager

from hassette import Hassette
from hassette.resources.base import Resource

Failure = tuple[Resource, BaseException]


# --8<-- [start:failure_sink]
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


# --8<-- [end:failure_sink]
