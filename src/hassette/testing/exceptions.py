"""Exception types for hassette.testing.

* :class:`HandlerError` — handlers, jobs or tasks the app runs failed; raised by the ``simulate_*`` calls,
  ``drain_task_bucket``, ``trigger_due_jobs`` and, for failures no harness call surfaced, a clean harness exit.
* :class:`DrainTimeout` — a drain did not reach quiescence within its deadline.

A test that wants either outcome of a ``simulate_*`` call catches ``(HandlerError, DrainTimeout)``.
"""


class HandlerError(ExceptionGroup):
    """Handlers, jobs or tasks run by the app under test raised.

    An ``ExceptionGroup`` of the original exceptions, so pytest prints every traceback. Each member carries one note
    naming what failed, as ``<what>: <name>``: ``handler: <listener>``, ``job: <job name>``, ``task: <task name>``,
    ``predicate: <listener or job>``, ``trigger: <job name>``, ``error handler: <function>`` or
    ``service: <service>``.

    Raised even for a single failure, so the type doesn't depend on how many failed. Match one with
    ``pytest.raises(HandlerError)`` or ``pytest.RaisesGroup(ValueError)``, or handle members with
    ``except* ValueError``.
    """

    def derive(self, excs):  # pyright: ignore[reportIncompatibleMethodOverride]
        """Keep the ``HandlerError`` type through ``split()`` and ``subgroup()``."""
        return HandlerError(self.message, excs)


class DrainTimeout(Exception):  # noqa: N818  # "Timeout" names the outcome, like TimeoutError
    """Raised when AppTestHarness drain does not reach quiescence within its deadline.

    Carries a diagnostic message built by ``_raise_drain_timeout`` that
    includes pending task counts, pending task names, and — when applicable —
    a hint about debounce windows.

    Does NOT inherit from :class:`TimeoutError`: a drain timeout is a test-harness failure, distinct from the stdlib
    ``TimeoutError`` that ``wait_for()`` and a hung startup raise.
    """
