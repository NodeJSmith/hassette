"""Shared free functions and constants for the cache package.

Module-level functions used by both :class:`~hassette.cache.wrapper.AsyncCache` and
:class:`~hassette.cache.sync.SyncCache`. Neither class inherits from a shared base --
async/sync makes direct inheritance awkward, so DDL, TTL resolution, serialization, and
key validation live here as free functions that both import and call directly.
"""

import logging
import pickle
from collections.abc import Sequence
from typing import Any

from hassette.utils.aiosqlite_utils import SQLITE_BUSY_TIMEOUT_MS, checkpoint_blocked

logger = logging.getLogger(__name__)

DESERIALIZE_FAILED = object()
"""Sentinel returned by :func:`deserialize` when unpickling fails.

Distinct from ``None`` -- callers may have legitimately cached a ``None`` value, and
that must round-trip as ``None`` rather than be mistaken for a failed deserialize.
"""

MISSING = object()
"""Sentinel used by ``get_or_set()`` implementations to distinguish a cache miss from a
legitimately-stored ``None`` value.

``get()`` returns ``None`` for both a missing key and a stored ``None`` value, so
``get_or_set()`` cannot use ``is not None`` to detect a hit -- doing so would re-invoke
the creator (and overwrite the cache) every time a caller stores ``None``. Passing
``default=MISSING`` and checking ``is not MISSING`` distinguishes the two cases.
"""

SCHEMA_DDL = ("CREATE TABLE IF NOT EXISTS cache_entries (key TEXT PRIMARY KEY, value BLOB NOT NULL, expires_at REAL)",)
"""DDL statements to run during cache initialization, in order."""

SUPPORTED_SCHEMA_VERSION = 0
"""Highest ``PRAGMA user_version`` this code reads; ``AsyncCache.initialize()`` refuses a file stamped higher.

Nothing stamps the version yet, so every cache file is at 0, today's pickled-value format.
"""

WRITE_PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}",
    "PRAGMA synchronous = NORMAL",
)
"""Pragmas every connection that writes a cache file sets, in order.

``synchronous = NORMAL`` matches ``hassette.db``. It trades durability for fewer fsyncs, down from SQLite's default
``FULL``: in WAL mode it can't corrupt the file, but a power cut can roll back the last commits. ``journal_mode``
rewrites the file header, so ``AsyncCache`` runs these only after its open checks pass.
"""


def log_checkpoint_outcome(row: Sequence[Any] | None) -> None:
    """Warn if a ``CHECKPOINT_TRUNCATE_SQL`` result row says it was blocked.

    A blocked checkpoint (a reader held the WAL open past the busy timeout) doesn't raise. It is
    best-effort here -- the data is already cleared and a later auto-checkpoint returns the space --
    so it is logged, not raised.
    """
    if checkpoint_blocked(row):
        result = None if row is None else tuple(row)
        logger.warning("Cache clear: WAL checkpoint did not complete (%s); disk space is returned later", result)


def resolve_ttl(ttl: int | None, default_ttl: int | None) -> int | None:
    """Resolve the effective TTL (seconds) for a ``set()`` call.

    Resolution order: per-call ``ttl`` -> instance ``default_ttl`` -> ``None`` (persist
    indefinitely). ``ttl=0`` is passed through unchanged -- callers special-case it as
    "delete any existing entry, don't store the new value".
    """
    if ttl is not None:
        return ttl
    return default_ttl


def serialize(value: object) -> bytes:
    """Pickle *value* for storage in the ``cache_entries.value`` BLOB column."""
    return pickle.dumps(value)


def deserialize(blob: bytes, key: str) -> object:
    """Unpickle a cached blob.

    Returns the unpickled value, or the :data:`DESERIALIZE_FAILED` sentinel (after
    logging a warning) if the blob can't be unpickled. Cached classes can be renamed,
    moved, or have their fields changed between restarts, and arbitrary corrupt bytes
    can fail in a variety of ways depending on exactly where the pickle stream breaks
    -- rather than crash, treat any of these as a cache miss. The caller is responsible
    for checking for the sentinel (not ``None`` -- a stored value can legitimately be
    ``None``) and deleting the stale row.
    """
    try:
        return pickle.loads(blob)  # noqa: S301 -- trusted local cache storage, not external input
    except Exception:
        # Broad on purpose: a cached class's own __setstate__/__reduce__ can raise any
        # exception type, and a corrupt stream can fail in many ways. BaseException
        # subclasses (KeyboardInterrupt, CancelledError) still propagate.
        logger.warning("Failed to deserialize cached value for key %r; treating as cache miss", key, exc_info=True)
        return DESERIALIZE_FAILED


def validate_key(key: str) -> None:
    """Validate a cache key.

    Raises:
        ValueError: If *key* is not a non-empty string.
    """
    if not isinstance(key, str) or not key:
        raise ValueError(f"Cache key must be a non-empty string, got {key!r}")
