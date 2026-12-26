"""The ``run_*`` convenience methods of :class:`~hassette.scheduler.scheduler.Scheduler`."""

# house-lint: ignore-file[HSL104] - too many run_* delegates share one signature by design for per-copy pragmas

import typing
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from whenever import ZonedDateTime

from hassette.types.types import IfExistsPolicy

from .triggers import After, Cron, Daily, Every, Once

if typing.TYPE_CHECKING:
    from hassette_wire import ExecutionMode

    from hassette.types import JobCallable, TriggerProtocol
    from hassette.types.types import SchedulerErrorHandlerType, SchedulerPredicate

    from .classes import Job


class SchedulerConvenienceMixin:
    """``run_*`` methods on :class:`~hassette.scheduler.scheduler.Scheduler`; each builds a ``schedule`` trigger."""

    if typing.TYPE_CHECKING:

        def schedule(
            self,
            func: "JobCallable",
            trigger: "TriggerProtocol",
            *,
            name: str,
            group: str | None = None,
            jitter: float | None = None,
            timeout: float | None = None,
            timeout_disabled: bool = False,
            mode: "ExecutionMode | str | None" = None,
            on_error: "SchedulerErrorHandlerType | None" = None,
            if_exists: IfExistsPolicy = "error",
            args: tuple[Any, ...] | None = None,
            kwargs: Mapping[str, Any] | None = None,
            where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
        ) -> "Job":
            """Type-checking stub for :meth:`Scheduler.schedule`, which registers a job for any trigger."""
            ...

    def run_in(
        self,
        func: "JobCallable",
        delay: float = 0,
        *,
        minutes: float = 0,
        hours: float = 0,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run after a fixed delay (one-shot). A system clock change doesn't affect the delay.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Args:
            func: The function to run.
            delay: Delay component in seconds. ``run_in(func, 30)`` waits 30 seconds.
            minutes: Delay component in minutes. Components add up: ``minutes=1, delay=30`` waits 90 seconds.
            hours: Delay component in hours. A total under 1 second raises ``ValueError`` (whole-second resolution).
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time. See ``schedule()``.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap mode. Accepted for API uniformity; no effect on one-shot jobs. See ``schedule()``.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists. See :meth:`add_job`.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution. See ``schedule()``.

        Returns:
            The scheduled job.
        """
        trigger = After(seconds=delay, minutes=minutes, hours=hours)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_once(
        self,
        func: "JobCallable",
        at: str | ZonedDateTime,
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        if_past: Literal["tomorrow", "error"] = "tomorrow",
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run once at a specific wall-clock time (one-shot).

        The job is registered, and ``job.db_id`` set, when the call returns.

        Args:
            func: The function to run.
            at: Target time. A ``"HH:MM"`` string (today in the configured
                timezone — falls back to the process timezone when unset —
                or tomorrow if already past) or a ``ZonedDateTime``.
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            if_past: Behaviour when the target time is in the past at construction
                time. ``"tomorrow"`` (default) defers by one day. ``"error"`` raises
                ``ValueError``. For ``ZonedDateTime`` inputs, ``if_past`` has no
                effect — the job always fires immediately if the instant is in the past.
            mode: Overlap mode. Accepted for API uniformity; has no overlap effect for
                one-shot jobs since they never re-fire. See ``schedule()`` for the four
                values, tier-aware default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.
        """
        trigger = Once(at=at, if_past=if_past)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_every(
        self,
        func: "JobCallable",
        hours: float = 0,
        minutes: float = 0,
        seconds: float = 0,
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run at a fixed interval. A system clock change doesn't affect the interval.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Args:
            func: The function to run.
            hours: Interval hours component.
            minutes: Interval minutes component.
            seconds: Interval seconds component. The total must be a whole number of seconds, at least 1.
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap behavior when a prior invocation is still running as the next
                tick becomes due. See ``schedule()`` for the four values, tier-aware
                default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.
        """
        trigger = Every(hours=hours, minutes=minutes, seconds=seconds)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_minutely(
        self,
        func: "JobCallable",
        minutes: int = 1,
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run every N minutes.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Args:
            func: The function to run.
            minutes: The minute interval (must be >= 1).
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap behavior when a prior invocation is still running as the next
                tick becomes due. See ``schedule()`` for the four values, tier-aware
                default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.
        """
        if minutes < 1:
            raise ValueError("Minute interval must be at least 1")
        trigger = Every(minutes=minutes)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_hourly(
        self,
        func: "JobCallable",
        hours: int = 1,
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run every N hours.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Args:
            func: The function to run.
            hours: The hour interval (must be >= 1).
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap behavior when a prior invocation is still running as the next
                tick becomes due. See ``schedule()`` for the four values, tier-aware
                default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.
        """
        if hours < 1:
            raise ValueError("Hour interval must be at least 1")
        trigger = Every(hours=hours)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_daily(
        self,
        func: "JobCallable",
        at: str = "00:00",
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run once per day at a fixed wall-clock time.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Uses a cron-based trigger internally to ensure DST-correct, wall-clock-aligned
        scheduling. This avoids the 24-hour drift bug of interval-based daily scheduling.

        Args:
            func: The function to run.
            at: Target wall-clock time in ``"HH:MM"`` format (default ``"00:00"``).
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap behavior when a prior invocation is still running as the next
                tick becomes due. See ``schedule()`` for the four values, tier-aware
                default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.
        """
        trigger = Daily(at=at)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_cron(
        self,
        func: "JobCallable",
        expression: str,
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job using a cron expression.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Accepts both 5-field (standard Unix cron: ``minute hour dom month dow``)
        and 6-field expressions (seconds appended as a 6th field per croniter
        convention: ``minute hour dom month dow second``).

        Args:
            func: The function to run.
            expression: A valid 5- or 6-field cron expression.
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap behavior when a prior invocation is still running as the next
                tick becomes due. See ``schedule()`` for the four values, tier-aware
                default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.

        Raises:
            ValueError: If the cron expression is syntactically invalid.
        """
        trigger = Cron(expression)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )
