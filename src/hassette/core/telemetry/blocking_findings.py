"""Turn fetched ``blocking_events`` aggregates into findings: pure grouping, no DB access.

SQL groups attributed events by distinct stored stack and handler; this module classifies each
group's stack and merges groups into one ``BlockingFinding`` per app call site (file, line, and
function), so each finding is one thing to fix. Groups with no app-code frame (no stack captured,
or written before structured frames existed) merge per handler instead, marked as having no
captured call site. Unattributed events are summarized for the diagnostics page without crediting
any app.
"""

from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from logging import getLogger
from pathlib import PurePath
from typing import Any

from hassette_wire import (
    BlockingFinding,
    BlockingFrameRef,
    BlockingHandlerRef,
    BlockingInstanceRef,
    BlockingTier,
    StackFrame,
    UnattributedBlockingResponse,
    UnattributedStall,
)

from hassette.utils.stack_frames import FrameClassifier, decode_frames

LOGGER = getLogger(__name__)


@dataclass
class FindingBuilder:
    """Accumulates one finding's groups; groups arrive most recently seen first."""

    app_key: str
    tier: BlockingTier
    call_site: BlockingFrameRef | None
    call_site_is_user_code: bool
    detected_in_package: str | None
    callee: BlockingFrameRef | None
    primitive: str | None
    last_seen_ts: float
    latest_stack: list[StackFrame]
    handlers: dict[tuple[str, int], BlockingHandlerRef] = field(default_factory=dict)
    instances: dict[str | None, BlockingInstanceRef] = field(default_factory=dict)
    """One ref per instance name; the ``None`` key merges older rows stored without one."""
    event_count: int = 0
    max_stall_ms: float | None = None
    stall_sum_ms: float = 0.0
    stall_count: int = 0

    def add(self, group: Mapping[str, Any]) -> None:
        """Fold one group row's counts, stalls, handler and instance into the finding."""
        self.event_count += group["event_count"]
        # max_stall_ms is NULL only when none of the group's events recorded a stall (Tier 2 rows
        # never do), and then the group adds nothing to any of the three stall aggregates.
        if group["max_stall_ms"] is not None:
            stall = group["max_stall_ms"]
            self.max_stall_ms = stall if self.max_stall_ms is None else max(self.max_stall_ms, stall)
            self.stall_sum_ms += group["stall_sum_ms"]
            self.stall_count += group["stall_count"]
        handler = handler_ref(group)
        if handler is not None:
            self.handlers.setdefault((handler.kind, handler.id), handler)
        name = group["instance_name"]
        self.instances.setdefault(name, BlockingInstanceRef(name=name))

    def build(self) -> BlockingFinding:
        """Return the finding for every group added so far."""
        return BlockingFinding(
            app_key=self.app_key,
            tier=self.tier,
            call_site=self.call_site,
            call_site_is_user_code=self.call_site_is_user_code,
            detected_in_package=self.detected_in_package,
            callee=self.callee,
            primitive=self.primitive,
            handlers=list(self.handlers.values()),
            # Named refs by name, then the merged no-name ref last.
            instances=sorted(self.instances.values(), key=lambda inst: (inst.name is None, inst.name or "")),
            event_count=self.event_count,
            max_stall_ms=self.max_stall_ms,
            avg_stall_ms=self.stall_sum_ms / self.stall_count if self.stall_count else None,
            last_seen_ts=self.last_seen_ts,
            latest_stack=self.latest_stack,
        )


def handler_ref(row: Mapping[str, Any]) -> BlockingHandlerRef | None:
    """The listener or job whose execution produced ``row``, or ``None`` when it didn't resolve."""
    if row["listener_id"] is not None and row["listener_name"] is not None:
        return BlockingHandlerRef(
            kind="listener",
            id=row["listener_id"],
            name=row["listener_name"],
            handler_method=row["listener_method"],
            instance_name=row["instance_name"],
        )
    if row["job_id"] is not None and row["job_name"] is not None:
        return BlockingHandlerRef(
            kind="job",
            id=row["job_id"],
            name=row["job_name"],
            handler_method=row["job_method"],
            instance_name=row["instance_name"],
        )
    return None


def all_apps_classifier(app_dirs: Mapping[str, PurePath]) -> FrameClassifier:
    """A classifier treating every configured app directory as user code, for stacks no app owns."""
    return FrameClassifier.for_current_interpreter(sorted(set(app_dirs.values())))


def classifier_for_apps(app_dirs: Mapping[str, PurePath]) -> Callable[[str], FrameClassifier]:
    """Build a lookup from app key to that app's classifier.

    An app missing from the current config (removed since its rows were written) gets
    ``all_apps_classifier``.
    """
    fallback = all_apps_classifier(app_dirs)
    per_app = {key: FrameClassifier.for_current_interpreter([app_dir]) for key, app_dir in app_dirs.items()}

    def classifier_for(app_key: str) -> FrameClassifier:
        return per_app.get(app_key, fallback)

    return classifier_for


def group_findings(
    groups: Iterable[Mapping[str, Any]], classifier_for: Callable[[str], FrameClassifier], *, min_events: int
) -> list[BlockingFinding]:
    """Merge per-stack event groups (most recently seen first) into findings, most recently seen first.

    Each group is one distinct stored stack and handler with SQL aggregates over its events
    (``event_count``, ``max_stall_ms``, ``stall_sum_ms``, ``stall_count``, ``last_seen_ts``).

    A Tier 1 (watchdog) finding with fewer than ``min_events`` merged events is dropped: a lag event
    is evidence, not proof, so it counts only once it recurs. Tier 2 findings are exact and kept.
    """
    groups = list(groups)
    builders: dict[Hashable, FindingBuilder] = {}
    for group, frames in zip(groups, decode_stacks(groups, id_field="latest_event_id"), strict=True):
        app_key: str = group["app_key"]
        key, builder = start_finding(group, app_key, frames, classifier_for(app_key))
        builders.setdefault(key, builder).add(group)
    # Dicts keep insertion order and groups arrive most recently seen first, so this is last-seen order.
    return [b.build() for b in builders.values() if b.tier != "watchdog" or b.event_count >= min_events]


def decode_stacks(rows: Sequence[Mapping[str, Any]], *, id_field: str) -> list[list[StackFrame]]:
    """Decode each row's ``frames`` column, reading an undecodable value as no frames.

    Undecodable values are reported in one warning per call, not one per row, naming the
    ``id_field`` of the first such row so it can be inspected.
    """
    stacks: list[list[StackFrame]] = []
    unreadable: list[int] = []
    for row in rows:
        frames = decode_frames(row["frames"])
        if frames is None:
            unreadable.append(row[id_field])
        stacks.append(frames or [])
    if unreadable:
        LOGGER.warning(
            "blocking_events.frames could not be decoded for %d row(s); they read as having no stack",
            len(unreadable),
            extra={"unreadable_count": len(unreadable), "sample_event_id": unreadable[0]},
        )
    return stacks


def start_finding(
    group: Mapping[str, Any], app_key: str, frames: list[StackFrame], classifier: FrameClassifier
) -> tuple[Hashable, FindingBuilder]:
    """Return the finding key for ``group`` and a builder seeded from it (used if the key is new).

    A Tier 1 group whose stack holds no app-code frame, and a Tier 2 group with no stored frame,
    both fall through to the per-handler "call site not captured" key at the bottom.
    """
    tier = group["tier"]
    primitive = group["primitive"]
    base = {
        "app_key": app_key,
        "tier": tier,
        "primitive": primitive,
        "last_seen_ts": group["last_seen_ts"],
        "latest_stack": frames,
    }
    if tier == "watchdog":
        idx = classifier.find_call_site(frames)
        if idx is not None:
            site = frames[idx]
            callee = classifier.ref(frames[idx - 1]) if idx > 0 else None
            return (
                ("site", tier, app_key, site.filename, site.lineno, site.function),
                FindingBuilder(
                    **base,
                    call_site=classifier.ref(site),
                    call_site_is_user_code=True,
                    detected_in_package=None,
                    callee=callee,
                ),
            )
    elif frames:
        site = frames[0]
        is_user = classifier.is_user_code(site.filename)
        return (
            ("site", tier, app_key, primitive, site.filename, site.lineno, site.function),
            FindingBuilder(
                **base,
                call_site=classifier.ref(site),
                call_site_is_user_code=is_user,
                detected_in_package=None if is_user else classifier.top_level_package(site),
                callee=None,
            ),
        )
    handler = handler_ref(group)
    handler_key = (handler.kind, handler.id) if handler is not None else None
    return (
        ("uncaptured", tier, app_key, primitive, handler_key),
        FindingBuilder(**base, call_site=None, call_site_is_user_code=False, detected_in_package=None, callee=None),
    )


def summarize_unattributed(
    totals: Mapping[str, Any], recent_rows: Sequence[Mapping[str, Any]], classifier: FrameClassifier
) -> UnattributedBlockingResponse:
    """Summarize unattributed stalls for the diagnostics page.

    ``totals`` holds the SQL counts and max over the whole window; ``recent_rows`` are the newest
    individual rows, listed with their stacks.
    """
    recent: list[UnattributedStall] = []
    for row, frames in zip(recent_rows, decode_stacks(recent_rows, id_field="id"), strict=True):
        idx = classifier.find_call_site(frames)
        recent.append(
            UnattributedStall(
                detected_ts=row["detected_ts"],
                tier=row["tier"],
                # NULL reason predates migration 007; source_tier='framework' is all it can say.
                reason="displaced" if row["reason"] == "displaced" else "framework",
                stall_duration_ms=row["stall_duration_ms"],
                primitive=row["primitive"],
                app_frame=classifier.ref(frames[idx]) if idx is not None else None,
                stack=frames,
            )
        )
    return UnattributedBlockingResponse(
        total_count=totals["total_count"],
        displaced_count=totals["displaced_count"],
        framework_count=totals["total_count"] - totals["displaced_count"],
        max_stall_ms=totals["max_stall_ms"],
        recent=recent,
    )
