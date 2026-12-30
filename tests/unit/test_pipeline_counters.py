"""PipelineCounters: closed counter enum and a thread-safe process-wide registry."""

import threading
from pathlib import Path

import pytest

import hassette.pipeline_counters as pipeline_counters_module
from hassette.core.core import Hassette
from hassette.pipeline_counters import CounterKind, PipelineCounter, PipelineCounters
from hassette.testing.config import make_test_config

THREAD_COUNT = 8
INCREMENTS_PER_THREAD = 5_000


def test_every_member_has_stage_reason_and_kind() -> None:
    """Each member carries a non-empty stage and reason and a CounterKind."""
    for counter in PipelineCounter:
        assert counter.stage
        assert counter.reason
        assert isinstance(counter.kind, CounterKind)


def test_stage_reason_pairs_are_unique() -> None:
    """No two members share a (stage, reason) pair."""
    pairs = [(c.stage, c.reason) for c in PipelineCounter]
    assert len(pairs) == len(set(pairs))


def test_non_loss_kinds() -> None:
    """Only the framework-sample filter is sampled, the error handler a failure and the closed socket repaired."""
    others = {
        PipelineCounter.EXECUTION_FILTER_FRAMEWORK_SAMPLED: CounterKind.SAMPLED,
        PipelineCounter.ERROR_HANDLER_HANDLER_RAISED: CounterKind.FAILURE,
        PipelineCounter.WS_CLIENT_CLOSED_TOO_SLOW: CounterKind.REPAIRED,
    }
    assert all(c.kind is others.get(c, CounterKind.LOSS) for c in PipelineCounter)


def test_counts_start_at_zero() -> None:
    """A fresh registry reports zero for every member."""
    counters = PipelineCounters()
    assert counters.snapshot() == dict.fromkeys(PipelineCounter, 0)


def test_increment_and_get() -> None:
    """Increment adds 1 by default or n when given, and only to the named counter."""
    counters = PipelineCounters()
    counters.increment(PipelineCounter.LOG_QUEUE_OVERFLOW)
    counters.increment(PipelineCounter.LOG_QUEUE_OVERFLOW, n=4)

    assert counters.get(PipelineCounter.LOG_QUEUE_OVERFLOW) == 5
    assert counters.get(PipelineCounter.EXECUTION_WRITE_SHUTDOWN) == 0


def test_snapshot_is_a_copy() -> None:
    """Mutating a snapshot or incrementing after it does not change the other."""
    counters = PipelineCounters()
    counters.increment(PipelineCounter.WS_CLIENT_CLOSED_TOO_SLOW, n=2)

    snap = counters.snapshot()
    snap[PipelineCounter.WS_CLIENT_CLOSED_TOO_SLOW] = 99
    counters.increment(PipelineCounter.WS_CLIENT_CLOSED_TOO_SLOW)

    assert counters.get(PipelineCounter.WS_CLIENT_CLOSED_TOO_SLOW) == 3
    assert counters.snapshot()[PipelineCounter.WS_CLIENT_CLOSED_TOO_SLOW] == 3


def test_concurrent_increments_sum_correctly() -> None:
    """Increments from several threads at once are never lost."""
    counters = PipelineCounters()
    barrier = threading.Barrier(THREAD_COUNT)

    def worker() -> None:
        barrier.wait()
        for _ in range(INCREMENTS_PER_THREAD):
            counters.increment(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW)

    threads = [threading.Thread(target=worker) for _ in range(THREAD_COUNT)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == THREAD_COUNT * INCREMENTS_PER_THREAD


def test_hassette_owns_a_registry_from_construction(tmp_path: Path) -> None:
    """Hassette sets pipeline_counters in __init__."""
    hassette = Hassette(make_test_config(data_dir=tmp_path))
    assert isinstance(hassette.pipeline_counters, PipelineCounters)


@pytest.mark.parametrize(
    "counter", [c for c in PipelineCounter if c.kind in (CounterKind.LOSS, CounterKind.FAILURE)], ids=lambda c: c.name
)
def test_every_shown_counter_is_described(counter: PipelineCounter) -> None:
    description = counter.description

    assert description is not None, "a loss or failure counter needs a part, name, meaning and reason"
    assert all((description.subject.part, description.subject.name, description.subject.meaning, description.why))


def test_only_losses_and_failures_are_described() -> None:
    """A description is what gets a counter shown, so a sampled or repaired one must not have it."""
    described = {c.kind for c in PipelineCounter if c.description is not None}

    assert described == {CounterKind.LOSS, CounterKind.FAILURE}


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def time(self) -> float:
        return self.now


def test_increments_collect_into_five_minute_slices(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock(600.0)
    monkeypatch.setattr(pipeline_counters_module, "time", clock)
    counters = PipelineCounters()
    counter = PipelineCounter.LOG_QUEUE_OVERFLOW

    counters.increment(counter, 2)
    clock.now = 899.0
    counters.increment(counter)
    clock.now = 900.0
    counters.increment(counter)

    assert [(s.slice_start, s.count, s.first_ts, s.last_ts) for s in counters.unsaved()] == [
        (600.0, 3, 600.0, 899.0),
        (900.0, 1, 900.0, 900.0),
    ]


def test_mark_saved_keeps_what_was_counted_since(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline_counters_module, "time", Clock(600.0))
    counters = PipelineCounters()
    counter = PipelineCounter.LOG_QUEUE_OVERFLOW
    counters.increment(counter, 2)
    saved = counters.unsaved()
    counters.increment(counter, 5)

    counters.mark_saved(saved)

    assert [s.count for s in counters.unsaved()] == [5]
    counters.mark_saved(counters.unsaved())
    assert counters.unsaved() == []
    assert counters.get(counter) == 7


def test_adding_nothing_leaves_no_slice() -> None:
    counters = PipelineCounters()

    counters.increment(PipelineCounter.LOG_QUEUE_OVERFLOW, 0)

    assert counters.unsaved() == []
