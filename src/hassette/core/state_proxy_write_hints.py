"""The state cache's own-write hints: how ``set_state`` reads and updates the cache around its own writes."""

import copy
from enum import StrEnum, auto
from typing import TYPE_CHECKING, Any, cast

from whenever import Instant

from hassette.core.state_proxy_sync import StateCacheFreshness

if TYPE_CHECKING:
    from logging import Logger

    from fair_async_rlock import FairAsyncRLock

    from hassette.events import HassStateDict


class WriteReplyOutcome(StrEnum):
    """What ``StateProxy.store_write_reply`` did with a write's reply. Skips are checked in the order listed."""

    STORED = auto()
    """Stored: the cache now holds a copy of the reply."""
    MALFORMED = auto()
    """Skipped: the reply isn't a state dict, or carries no parsable ``last_updated`` to order it by."""
    NOT_FRESH = auto()
    """Skipped: the cache isn't FRESH, so the next synchronization owns the entry."""
    NOT_NEWER = auto()
    """Skipped: the cached entry's ``last_updated`` is the same as the reply's or newer."""


class StateProxyWriteHints:
    """``StateProxy``'s cache reads and writes for this process's own ``set_state`` and ``delete_entity`` calls.

    Hints, not events: none is journaled or carries a generation, each acts only while the cache is FRESH,
    and the entity's own ``state_changed`` event still applies through ``apply_state_change`` when it arrives.
    A mixin only to keep ``state_proxy.py`` to a readable size; ``StateProxy`` is its one host.
    """

    states: dict[str, "HassStateDict"]
    lock: "FairAsyncRLock"
    logger: "Logger"
    _cache_freshness: StateCacheFreshness

    def get_fresh_state(self, entity_id: str) -> "HassStateDict | None":
        """Get the cached state for an entity only while the cache is FRESH.

        For callers that must not act on data the framework knows may be out of date, such as
        ``set_state``'s attribute merge. Never raises for an unavailable cache.

        Returns:
            The cache's own dict (don't mutate it, see ``get_state``), or None when the cache isn't
            FRESH or doesn't hold the entity.
        """
        if self._cache_freshness != StateCacheFreshness.FRESH:
            return None
        return self.states.get(entity_id)

    async def store_write_reply(self, entity_id: str, reply: Any) -> WriteReplyOutcome:
        """Store Home Assistant's reply to a successful ``set_state`` POST as the entity's cached state.

        One of the cache's per-entity write paths, beside ``apply_state_change`` and
        ``evict_deleted_entity`` (synchronization commits and shutdown replace the whole map). It exists so a
        ``set_state`` made right after another one on the same entity merges against the first one's attributes
        before that write's ``state_changed`` event arrives.

        It is a freshness hint, not an event: it isn't journaled and carries no generation, and no listener
        fires from it. The entity's own event still applies when it arrives, even after a newer reply was stored
        (``apply_state_change`` compares no stamps), and a synchronization that commits over the stored reply is
        corrected by that event. It stores only while the cache is FRESH, and only over an absent entry or one
        whose ``last_updated`` is older than the reply's. The stored dict is a deep copy, so the cache owns an
        object no caller holds.

        Args:
            entity_id: The entity the write targeted, and the key the reply is stored under. The caller passes
                it so a malformed reply can't pick the key, and so the warning can name the entity.
            reply: Home Assistant's reply, the entity's full new state. A reply that isn't a dict, or has no parsable
                ``last_updated``, is not stored: Home Assistant always sends both, so either means its reply
                contract changed and the write-back has stopped working, which is logged as a WARNING.

        Returns:
            Whether the reply was stored, or which condition skipped it.
        """
        if not isinstance(reply, dict):
            return self.reject_malformed_reply(entity_id, f"is a {type(reply).__name__}, not a state dict")
        state = cast("HassStateDict", reply)
        reply_updated = parse_last_updated(state)
        if reply_updated is None:
            return self.reject_malformed_reply(entity_id, "has no parsable last_updated")
        async with self.lock:
            if self._cache_freshness != StateCacheFreshness.FRESH:
                return WriteReplyOutcome.NOT_FRESH
            cached = self.states.get(entity_id)
            cached_updated = parse_last_updated(cached) if cached is not None else None
            if cached_updated is not None and cached_updated >= reply_updated:
                return WriteReplyOutcome.NOT_NEWER
            self.states[entity_id] = copy.deepcopy(state)
            return WriteReplyOutcome.STORED

    def reject_malformed_reply(self, entity_id: str, problem: str) -> WriteReplyOutcome:
        """Log a reply the write-back can't use at WARNING and report it as ``MALFORMED``."""
        self.logger.warning(
            "set_state reply for %s %s; the state cache was not updated",
            entity_id,
            problem,
            extra={"entity_id": entity_id},
        )
        return WriteReplyOutcome.MALFORMED

    async def evict_deleted_entity(self, entity_id: str) -> bool:
        """Drop an entity this process just deleted from Home Assistant, ahead of its removal event.

        Without it, a ``set_state`` made right after ``delete_entity`` would find the deleted entity in the
        cache and merge its attributes into the recreated one. Like ``store_write_reply`` it is a hint, not an
        event: it isn't journaled, it acts only while the cache is FRESH, and the removal event still applies
        (a no-op once the entry is gone). A ``set_state`` still in flight on the same entity can store it again
        afterwards; that is the racing-delete limitation the ``set_state`` docs describe.

        Returns:
            True if an entry was dropped.
        """
        async with self.lock:
            if self._cache_freshness != StateCacheFreshness.FRESH:
                return False
            return self.states.pop(entity_id, None) is not None


def parse_last_updated(state: "HassStateDict") -> Instant | None:
    """The state's ``last_updated`` as an ``Instant``, or None when it is missing or not an ISO timestamp."""
    raw = state.get("last_updated")
    if not isinstance(raw, str):
        return None
    try:
        return Instant.parse_iso(raw)
    except ValueError:
        return None
