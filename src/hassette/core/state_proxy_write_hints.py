"""The state cache's own-write hints: how ``set_state`` reads and updates the cache around its own writes."""

from typing import TYPE_CHECKING, Any, cast

from whenever import Instant

from hassette.core.state_proxy_sync import StateCacheFreshness

if TYPE_CHECKING:
    from logging import Logger

    from fair_async_rlock import FairAsyncRLock

    from hassette.events import HassStateDict


class StateProxyWriteHints:
    """``StateProxy``'s reads and eviction for this process's own ``set_state`` and ``delete_entity`` calls.

    Hints, not events: none is journaled or carries a generation, and the entity's own ``state_changed`` event
    still applies through ``apply_state_change`` when it arrives. ``get_fresh_state`` reads only a FRESH cache
    and ``evict_deleted_entity`` drops an entry only from one; the own-write marks are kept in any state
    until the entity is deleted or removed, or the proxy shuts down.
    ``state_changed`` events (plus synchronization commits, seeds and shutdown) are the only writers of entity
    state in the cache; a ``set_state`` reply is never stored. Instead ``note_own_write`` records the reply's
    ``last_updated`` per entity, and ``get_fresh_state`` reports a miss until the cache has caught up to it, so
    a write made before the previous write's event lands reads the entity from Home Assistant first.
    A mixin only to keep ``state_proxy.py`` to a readable size; ``StateProxy`` is its one host.
    """

    states: dict[str, "HassStateDict"]
    lock: "FairAsyncRLock"
    logger: "Logger"
    _cache_freshness: StateCacheFreshness
    _own_write_marks: dict[str, Instant]
    """Per entity, the newest ``last_updated`` among this process's ``set_state`` replies.

    Dropped when the entity is deleted or removed and on shutdown."""

    def get_fresh_state(self, entity_id: str) -> "HassStateDict | None":
        """Get the cached state for an entity only while the cache is FRESH and has caught up to our writes.

        For callers that must not act on data the framework knows may be out of date, such as
        ``set_state``'s attribute merge. Never raises for an unavailable cache.

        Returns:
            The cache's own dict (don't mutate it, see ``get_state``), or None when the cache isn't
            FRESH, doesn't hold the entity, or holds an entry older than this process's latest write to it
            (the write's ``state_changed`` event hasn't been applied yet). An entry with no parsable
            ``last_updated`` counts as older than any recorded write.
        """
        if self._cache_freshness != StateCacheFreshness.FRESH:
            return None
        cached = self.states.get(entity_id)
        if cached is None:
            return None
        mark = self._own_write_marks.get(entity_id)
        if mark is not None:
            cached_updated = parse_last_updated(cached)
            if cached_updated is None or cached_updated < mark:
                return None
        return cached

    def note_own_write(self, entity_id: str, reply: Any) -> bool:
        """Record the ``last_updated`` of Home Assistant's reply to this process's ``set_state`` POST.

        The mark is a high-water mark per entity: a reply older than the recorded one never lowers it. It is
        what lets ``get_fresh_state`` tell a cache that has applied the write's event from one that hasn't.
        Nothing is stored in ``states``. Needs no lock: it is synchronous, so no other task runs inside it.

        Args:
            entity_id: The entity the write targeted, and the key the mark is recorded under. The caller passes
                it so a malformed reply can't pick the key, and so the warning can name the entity.
            reply: Home Assistant's reply, the entity's full new state. A reply that isn't a dict, or has no
                parsable ``last_updated``, records nothing: Home Assistant always sends both, so either means its
                reply contract changed and back-to-back writes can no longer be ordered, which is logged as a
                WARNING.

        Returns:
            True if the reply carried a ``last_updated`` and it was considered, False if it was malformed.
        """
        if not isinstance(reply, dict):
            return self.reject_malformed_reply(entity_id, f"is a {type(reply).__name__}, not a state dict")
        reply_updated = parse_last_updated(cast("HassStateDict", reply))
        if reply_updated is None:
            return self.reject_malformed_reply(entity_id, "has no parsable last_updated")
        known = self._own_write_marks.get(entity_id)
        if known is None or reply_updated > known:
            self._own_write_marks[entity_id] = reply_updated
        return True

    def reject_malformed_reply(self, entity_id: str, problem: str) -> bool:
        """Log a reply ``note_own_write`` can't use at WARNING; returns False."""
        self.logger.warning(
            "set_state reply for %s %s; the write was not recorded, so a following set_state may merge from a "
            "cache that hasn't applied it yet",
            entity_id,
            problem,
            extra={"entity_id": entity_id},
        )
        return False

    async def evict_deleted_entity(self, entity_id: str) -> bool:
        """Drop an entity this process just deleted from Home Assistant, ahead of its removal event.

        Without it, a ``set_state`` made right after ``delete_entity`` would find the deleted entity in the
        cache and merge its attributes into the recreated one. It is a hint, not an event: it isn't journaled,
        it drops the entry only while the cache is FRESH, and the removal event still applies (a no-op once the
        entry is gone). It also forgets the entity's own-write mark, whatever the freshness. No reply puts the
        entity back in the cache, so a late ``set_state`` reply for it leaves the entry absent; that reply does
        record a new mark, which is harmless because the recreated entity's ``last_updated`` is newer.

        Returns:
            True if an entry was dropped.
        """
        async with self.lock:
            self._own_write_marks.pop(entity_id, None)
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
