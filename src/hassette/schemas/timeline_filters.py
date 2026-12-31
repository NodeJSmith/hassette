"""What a framework timeline read selects, shared by the web route and the query."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import get_args

from hassette_wire import TimelineEntryType, TimelineShow

SOURCE_RANKS: dict[TimelineEntryType, int] = {
    "session_start": 0,
    "connection": 1,
    "block": 2,
    "app": 3,
    "service": 4,
    "near_miss": 5,
    "run": 6,
    "write": 7,
    "session_end": 8,
}
"""Orders rows that share a timestamp, lowest first in time: a process starts before anything it records and ends
after it. Stored in cursors, so a change invalidates the ones already issued."""


@dataclass(frozen=True)
class TimelineFilters:
    """What a timeline read selects. ``None`` or empty means unfiltered."""

    since: float | None = None
    until: float | None = None
    app_key: str | None = None
    instance_name: str | None = None
    include: Collection[TimelineEntryType] = ()
    handlers: Sequence[str] = ()
    show: Collection[TimelineShow] = ()
    search: str | None = None
    named_entities: Sequence[str] = ()
    """Entity ids whose friendly name matches ``search``."""
    routine: bool = True
    miss_reasons: Sequence[str] = ()
    fold_failures: bool = False
    """List only the newest of identical failures. Ignored with ``search``, which lists every match."""

    @property
    def needle(self) -> str | None:
        """``search`` as compared, or ``None`` for a missing or blank one."""
        return (self.search or "").strip().lower() or None

    def sources(self) -> list[TimelineEntryType]:
        """The entry types that can hold a matching row."""
        if self.include:
            wanted = set(self.include)
        else:
            wanted = set(get_args(TimelineEntryType))
            if self.app_key is None:
                # Without an app, near misses and writes across every app drown the framework rows. A filter that
                # picks near misses out asks for them all the same.
                wanted.discard("write")
                if not (self.handlers or self.miss_reasons or "near_miss" in self.show):
                    wanted.discard("near_miss")
        if self.handlers:
            wanted.discard("write")
        if self.needle is not None:
            wanted &= {"run", "near_miss", "write"}
        if self.show:
            matching: set[TimelineEntryType] = set()
            if any(show not in ("near_miss", "restart") for show in self.show):
                matching.add("run")
            if "refused" in self.show:
                matching.add("write")
            if "near_miss" in self.show:
                matching.add("near_miss")
            if "restart" in self.show:
                matching.add("session_start")
            wanted &= matching
        return [kind for kind in SOURCE_RANKS if kind in wanted]
