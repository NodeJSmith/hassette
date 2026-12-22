"""Exception types for hassette.testing.

Contains exceptions raised by the AppTestHarness drain mechanism.

The drain exception hierarchy is rooted at ``DrainFailure`` so callers can
catch any drain-related failure uniformly::

    try:
        await harness.simulate_state_change(...)
    except DrainFailure:
        ...  # catches DrainTimeout

Subclasses:

* :class:`DrainTimeout` — drain did not reach quiescence within the deadline.

Handler and task failures are not drain failures: ``AppTestHarness`` raises the app's
collected failures when its ``async with`` block exits.

``DrainTimeout`` deliberately does **not** inherit from :class:`TimeoutError`.
The drain mechanism is a test-harness concern, so its timeout belongs to the
``DrainFailure`` hierarchy, where a single ``except DrainFailure:`` clause
catches it, rather than to the generic ``TimeoutError`` family.
"""


class DrainFailure(Exception):  # noqa: N818  # base class; its concrete subclass uses the Timeout suffix
    """Base class for all AppTestHarness drain failures.

    Catch drain failures with ``except DrainFailure:``. Do not raise this class
    directly — raise a subclass (:class:`DrainTimeout`).

    Note:
        The ``Failure`` suffix is intentional and deviates from the project's
        ``*Error``-suffix convention for exceptions. It signals that this
        class is a hierarchy root, not something to raise directly.
    """


class DrainTimeout(DrainFailure):
    """Raised when AppTestHarness drain does not reach quiescence within its deadline.

    Carries a diagnostic message built by ``_raise_drain_timeout`` that
    includes the counts and names of pending tasks and running error handlers,
    and — when applicable — a hint about debounce windows.

    Does NOT inherit from :class:`TimeoutError`: a drain timeout is a
    test-harness failure, caught as ``DrainTimeout`` or ``DrainFailure``.
    """
