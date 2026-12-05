"""Unit tests for the drain exception hierarchy.

``DrainTimeout`` is the drain's only failure: the drain only waits, and app failures are raised when
the ``AppTestHarness`` block exits. ``DrainFailure`` stays the base class, so ``except DrainFailure:``
keeps working.

The tests also document the deliberate clean-break decision: ``DrainTimeout``
does NOT inherit from :class:`TimeoutError`. Callers that previously caught
bare ``TimeoutError`` around drain calls must migrate to ``DrainTimeout`` (or
the broader ``DrainFailure``).
"""

import pytest

from hassette.testing import DrainFailure, DrainTimeout


def test_drain_timeout_is_drain_failure() -> None:
    """DrainTimeout can be caught as DrainFailure."""
    err = DrainTimeout("drain did not reach quiescence within 0.15s")
    assert isinstance(err, DrainFailure)


def test_drain_timeout_is_not_timeout_error() -> None:
    """DrainTimeout is a clean break — it is NOT a TimeoutError.

    This is intentional: the drain mechanism is a test-harness concern and
    raising a generic ``TimeoutError`` leaked that implementation detail to
    callers. If this test fails, someone has reintroduced multiple-inheritance
    with ``TimeoutError`` as a back-compat shim — revisit the hierarchy
    decision before allowing it.
    """
    err = DrainTimeout("unused")
    assert not isinstance(err, TimeoutError)


def test_except_drain_failure_catches_drain_timeout() -> None:
    """A single ``except DrainFailure:`` catches DrainTimeout."""
    with pytest.raises(DrainFailure):
        raise DrainTimeout("drain deadline exceeded")
