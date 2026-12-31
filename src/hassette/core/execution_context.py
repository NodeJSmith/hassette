"""The correlation fields of one handler or job execution, and the marker that credits blocking calls to it."""

from contextvars import Token
from dataclasses import dataclass
from typing import Literal, NamedTuple


@dataclass(frozen=True, kw_only=True)
class ExecutionContext:
    """Correlation fields identifying one handler or job execution.

    Built at the call site (``execute_handler``/``execute_job``) and passed whole to
    ``CommandExecutor.bind_execution_context``, which binds every field as a structlog
    contextvar. A new correlation field is added here and bound there; callers that don't
    set it are unaffected. ``unbind_execution_context`` unbinds every field by name.

    An empty ``app_key`` is normalized to ``None`` on construction, so every consumer sees
    the same value.
    """

    app_key: str | None
    instance_name: str | None
    execution_kind: Literal["handler", "job"] | None = None
    listener_id: int | None = None
    job_id: int | None = None

    def __post_init__(self) -> None:
        if not self.app_key:
            object.__setattr__(self, "app_key", None)


@dataclass(frozen=True)
class ExecutionMarker:
    """Whose code is running, for crediting blocking calls to an app.

    ``CommandExecutor.bind_execution_context`` puts one in ``CURRENT_EXECUTION`` for a handler or job, and
    ``running_hooks()`` for an app's lifecycle hooks. Both blocking-call tiers credit from there: Tier 2 reads it
    inline, and the Tier 1 watchdog reads it from the frozen task's context.
    """

    app_key: str | None
    instance_name: str | None
    execution_id: str | None = None
    """``None`` for a lifecycle hook, which isn't an execution."""
    listener_id: int | None = None
    """Listener row id when the execution is a bus handler, else ``None``."""
    job_id: int | None = None
    """Scheduled-job row id when the execution is a job, else ``None``."""


class ExecutionTokens(NamedTuple):
    """What ``bind_execution_context`` returns for ``unbind_execution_context`` to undo."""

    execution_id: Token[str | None]
    marker: Token[ExecutionMarker | None]
