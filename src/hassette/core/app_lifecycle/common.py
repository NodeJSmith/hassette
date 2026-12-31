"""Shared vocabulary for ``AppLifecycleService`` and its mixin modules."""

from collections.abc import Iterable
from dataclasses import replace
from logging import Logger

from hassette_wire import ResourceStatus

from hassette.schemas.app_outcomes import InstanceOutcome, OutcomeResult
from hassette.utils.exception_utils import exception_message, failure_type_name

# Short aliases for ResourceStatus members.
FAILED = ResourceStatus.FAILED
STARTING = ResourceStatus.STARTING
RUNNING = ResourceStatus.RUNNING
STOPPING = ResourceStatus.STOPPING
STOPPED = ResourceStatus.STOPPED
NOT_STARTED = ResourceStatus.NOT_STARTED

# Per-manifest upsert timeout. A failed write degrades one app's dashboard row — it must
# never block app startup or a hot-reload. See design doc "Persist trigger".
MANIFEST_UPSERT_TIMEOUT_SECONDS = 5.0

ALREADY_RUNNING_REASON = "already running"
"""A start's success reason for an instance that was already live."""

ALREADY_STOPPED_REASON = "already stopped"
"""A stop's success reason for a target with nothing tracked to stop."""

CLEARED_FAILURE_REASON = "was not running; cleared its failure"
"""A stop's success reason for a target that held only a failure entry."""

NOT_RUNNING_REASON = "it wasn't running, so start it to run it"
"""A reload's reason for an instance that wasn't running and wasn't stopped by hand, which it leaves stopped."""

LEFT_STOPPED_REASON = "it was stopped on purpose, so start it to run it again"
"""A reload's reason for an instance stopped by hand, which it leaves stopped."""

DISABLED_REASON = "it is disabled in the config, so start it to run it anyway"
"""A reload's reason for an instance it stopped because the app is disabled and nobody started it by hand."""

NO_OUTCOME_REASON = "no outcome was recorded"
"""A target's failure reason when nothing recorded an outcome for it and nothing raised."""

NOT_IN_CONFIG_REASON = "the instance is no longer in the app's config"
"""A target's failure reason when its instance was removed from the app's config."""

NEWER_CODE_NOTE = "newer app code is on disk but not loaded; use Reload changed to load it"
"""Added to a start's or reload's outcome when the app's file, or one it imports, changed on disk since it loaded."""

UNREAD_CONFIG_NOTE = "{files} changed since Hassette last read its config; use Reload changed to load the edit"
"""Added to a start's or reload's outcome when a TOML file changed on disk since the config was read."""

REJECTED_CONFIG_NOTE = "the last config edit was rejected, so this used the config from before it"
"""Added to a start's or reload's outcome while a rejected config edit stands."""

STOPPED_BEFORE_INIT_REASON = "stopped before it was initialized"
"""An instance process exit reached between its registration and its initialization."""

CLASS_LOAD_FAILED_PREFIX = "the app class failed to load: "
"""Leads a target's failure reason when its app class could not be loaded."""

STOP_FAILED_PREFIX = "the stop before it failed: "
"""Leads the stop half's failure in the reason of a reload that recreated the instance anyway."""


class ActionOutcomes:
    """What one pass did to each instance of an app, one slot per targeted name.

    A pass creates one for each app and passes it explicitly down the paths that settle each instance. A slot fills
    when its outcome is decided, so an outcome decided before a sibling or a later step raises is kept. ``finish``
    gives every target still undecided an outcome, so each target ends with exactly one.

    A reload decides each instance twice, in its stop half and then its create half, which it opens with
    ``begin_create_half``. ``_write`` keeps the rules for combining the two (spec 140 D6).
    """

    def __init__(self, targets: Iterable[str]) -> None:
        """Declare the targets: each targeted instance name, in the order its outcome reports."""
        self._targets = list(dict.fromkeys(targets))
        self._slots: dict[str, InstanceOutcome] = {}
        self._decided: set[str] = set()
        """Names with an outcome from the current half. A reload's create half clears its names from it;
        their slots keep the stop half's outcome until the create half writes over it."""

    @property
    def names(self) -> list[str]:
        """The targeted names, in display order."""
        return list(self._targets)

    def succeeded(self, name: str, reason: str | None = None) -> None:
        """Record that the instance is in the action's target state; ``reason`` notes a success that wasn't plain."""
        self._write(name, OutcomeResult.SUCCEEDED, reason, needs_restart=False)

    def unchanged(self, name: str, reason: str) -> None:
        """Record that the instance was already in the action's target state, so nothing was done to it."""
        self._write(name, OutcomeResult.SUCCEEDED, reason, needs_restart=False, unchanged=True)

    def left_stopped(self, name: str, reason: str) -> None:
        """Record that a reload left the instance stopped, because it was stopped by hand, never ran, or is disabled."""
        self._write(name, OutcomeResult.SUCCEEDED, reason, needs_restart=False, left_stopped=True)

    def failed(self, name: str, reason: str, *, needs_restart: bool = False) -> None:
        """Record a failure; ``needs_restart`` when this action left the instance flagged as needing a restart."""
        self._write(name, OutcomeResult.FAILED, reason, needs_restart=needs_restart)

    def refused(self, name: str, reason: str) -> None:
        """Record a refusal: the instance was already flagged as needing a hassette restart, so nothing was done."""
        self._write(name, OutcomeResult.REFUSED, reason, needs_restart=True)

    def begin_create_half(self, names: Iterable[str]) -> None:
        """Open a reload's create half: each of ``names`` needs an outcome from it, or ``finish`` fails it."""
        self._decided -= set(names)

    def fail_undecided(self, reason: str, names: Iterable[str] | None = None) -> None:
        """Record ``reason`` as the failure of every target (or each of ``names``) with no outcome from this half."""
        for name in self.names if names is None else names:
            if name not in self._decided:
                self.failed(name, reason)

    def add_note(self, name: str, note: str) -> None:
        """Add ``note`` to the reason of ``name``'s outcome, unless it was refused, when nothing was done."""
        outcome = self._slots.get(name)
        if outcome is not None and outcome.result is not OutcomeResult.REFUSED:
            reason = f"{outcome.reason}; {note}" if outcome.reason else note
            self._slots[name] = replace(outcome, reason=reason)

    def snapshot(self, names: Iterable[str] | None = None) -> tuple[InstanceOutcome, ...]:
        """The outcomes recorded so far (of ``names``, if given), in display order, leaving targets with none out."""
        wanted = set(self._targets if names is None else names)
        return tuple(self._slots[name] for name in self._targets if name in wanted and name in self._slots)

    def finish(self, names: Iterable[str]) -> tuple[InstanceOutcome, ...]:
        """Fail every one of ``names`` still undecided, then return their outcomes in display order."""
        names = set(names)
        self.fail_undecided(NO_OUTCOME_REASON, [name for name in self._targets if name in names])
        return self.snapshot(names)

    def _write(
        self,
        name: str,
        result: OutcomeResult,
        reason: str | None,
        *,
        needs_restart: bool,
        left_stopped: bool = False,
        unchanged: bool = False,
    ) -> None:
        """Record ``name``'s outcome. A later write replaces an earlier one, unless the earlier one newly flagged it.

        A reload's create half also carries its stop half's failure into the reason it writes.
        """
        if name not in self._targets:
            raise ValueError(f"instance {name!r} is not a target of this action (targets: {self.names})")
        previous = self._slots.get(name)
        first_in_half = name not in self._decided
        self._decided.add(name)
        # A failure that flagged the instance stands: the create half's refusal of the zombie this request
        # created must not relabel it a refusal, and nothing later can make it succeed.
        if previous is not None and previous.is_newly_flagged:
            return
        # A first write in a half over an earlier failure happens only in a reload's create half, so ``previous`` is
        # its stop half's failure, which didn't flag the instance. The create half's result decides (a success means
        # the instance runs), and the stop's failure stays in the reason so it isn't lost.
        if first_in_half and previous is not None and previous.result is OutcomeResult.FAILED:
            reason = "; ".join(part for part in (reason, f"{STOP_FAILED_PREFIX}{previous.reason}") if part)
        self._slots[name] = InstanceOutcome(
            instance_name=name,
            result=result,
            needs_restart=needs_restart,
            reason=reason,
            left_stopped=left_stopped,
            unchanged=unchanged,
        )


def log_refusals(logger: Logger, app_key: str, outcomes: Iterable[InstanceOutcome]) -> None:
    """Log one ERROR per refused instance, for a start or reload that has no response to carry the refusal.

    HTTP actions report refusals in their response and never log them. A pass logs the ones no request asked
    for, unless it served a reload of all or changed apps, whose result lists them.
    """
    for outcome in outcomes:
        if outcome.result is OutcomeResult.REFUSED:
            logger.error(
                "Not starting %s (app %r): it %s. Restart hassette to run it again",
                outcome.instance_name,
                app_key,
                outcome.reason,
            )


def failure_reason(exc: BaseException) -> str:
    """An exception's message for an outcome's ``reason``, or its type name when it has none."""
    return exception_message(exc) or failure_type_name(exc)
