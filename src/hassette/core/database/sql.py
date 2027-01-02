"""SQL helpers and constants shared by everything in ``core/database`` that reads or writes the database."""

import contextlib
import logging
import sqlite3
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

import aiosqlite

STORAGE_ERRORS = (sqlite3.Error, OSError, ValueError, TimeoutError)
"""Exceptions that mean the database failed, rather than a bug in the code using it.

Reads turn them into ``DatabaseUnavailableError``; best-effort writes and maintenance log them and carry on.
"""

SQL_BEGIN = "BEGIN"

CLEANUP_PROGRESS_LOG_INTERVAL = 10
"""Batches (retention) or iterations (size failsafe) between "in progress" log lines during a
long cleanup pass, so a pass that runs for minutes on a large backlog leaves a visible trail
instead of going silent until its final summary."""

FREE_PAGE_RECLAIM_CHUNK_PAGES = 2000
"""Pages ``reclaim_free_pages()`` frees per ``PRAGMA incremental_vacuum`` statement, so the free
list is drained in bounded steps rather than one statement that runs for as long as it takes."""

FREE_PAGE_RECLAIM_BUDGET_SECONDS = 20.0
"""Wall-clock budget for one ``reclaim_free_pages()`` call. A free list of hundreds of MiB takes
tens of seconds to reclaim while every other queued write waits; capping the call keeps that
wait well inside ``write_submit_timeout_seconds``, and the next cycle continues where it stopped."""


class LoggerOwner(Protocol):
    """Anything exposing a ``logger`` -- the only attribute ``safe_rollback`` reads from its owner."""

    logger: logging.Logger


async def safe_rollback(db: aiosqlite.Connection, owner: LoggerOwner, context: str) -> None:
    """Roll back a transaction, logging (not raising) if the rollback fails with a storage error.

    Only ``STORAGE_ERRORS`` from the rollback are logged and absorbed; any other exception
    propagates, since it points to a bug rather than a failed database.

    Callers remain responsible for handling the original exception (re-raising, logging,
    etc.) after this returns -- this only guards the rollback attempt itself. ``owner.logger``
    is read only on the failure path, so an owner whose rollback succeeds needs no configured
    logger.

    A failed rollback here leaves the shared write connection's transaction state unknown --
    the next queued write (heartbeat, another retention batch) executes against whatever was
    left behind, not a guaranteed-clean slate. The log message names that consequence rather
    than just the event.
    """
    try:
        await db.rollback()
    except STORAGE_ERRORS:
        owner.logger.exception("Rollback also failed for %s — write connection state is now unknown", context)


@contextlib.asynccontextmanager
async def write_transaction(db: aiosqlite.Connection, owner: LoggerOwner, context: str) -> AsyncIterator[None]:
    """Run the body in one explicit transaction: commit on success, roll back and re-raise on any exception.

    The explicit ``BEGIN`` is required because ``DatabaseService`` opens its connections with
    ``isolation_level=None`` (autocommit): without it each ``execute()`` in the body commits on its own and the
    rollback is a no-op.
    A failed rollback is logged through ``safe_rollback`` rather than replacing the original exception.

    A cancellation is not rolled back: whoever cancels must roll back (as ``catch_up_cleanup_at_startup`` does) or
    close the connection.
    """
    try:
        await db.execute(SQL_BEGIN)
        yield
        await db.commit()
    except Exception:  # any failure rolls back, then re-raises to the caller
        await safe_rollback(db, owner, context)
        raise


@dataclass(frozen=True, slots=True)
class FreePageReclaim:
    """Outcome of ``reclaim_free_pages()``."""

    reclaimed: int
    """Pages removed from the database's free list. The file only shrinks once the WAL is checkpointed."""

    remaining: int
    """Free pages still in the database afterward."""


async def read_int_pragma(db: aiosqlite.Connection, pragma: str) -> int:
    """Return the integer value of a read-only pragma such as ``freelist_count`` or ``page_size``.

    Raises:
        sqlite3.OperationalError: The pragma returned no row, so there is no value to report.
    """
    cursor = await db.execute(f"PRAGMA {pragma}")
    row = await cursor.fetchone()
    await cursor.close()
    if row is None:
        raise sqlite3.OperationalError(f"PRAGMA {pragma} returned no row")
    return row[0]


async def get_freelist_count(db: aiosqlite.Connection) -> int:
    """Return the number of unused pages in the database file."""
    return await read_int_pragma(db, "freelist_count")


async def get_live_data_mb(db: aiosqlite.Connection) -> float:
    """Return the size of the database's in-use pages in megabytes -- what deleting rows can shrink.

    Unlike the on-disk size, this excludes free pages and the WAL file, and it reads the same
    whether or not the WAL has been checkpointed.
    """
    page_count = await read_int_pragma(db, "page_count")
    free = await get_freelist_count(db)
    page_size = await read_int_pragma(db, "page_size")
    return (page_count - free) * page_size / (1024 * 1024)


async def run_incremental_vacuum(db: aiosqlite.Connection, pages: int) -> None:
    """Run ``PRAGMA incremental_vacuum``, freeing up to ``pages`` pages.

    The pragma frees one page per statement step, so ``execute()`` alone frees a single page;
    fetching the (empty) result steps it to completion.
    """
    cursor = await db.execute(f"PRAGMA incremental_vacuum({pages})")
    await cursor.fetchall()
    await cursor.close()


async def reclaim_free_pages(db: aiosqlite.Connection) -> FreePageReclaim:
    """Drain the free list in ``FREE_PAGE_RECLAIM_CHUNK_PAGES`` chunks until empty or out of time.

    Stops early when a chunk frees nothing -- the database is not in ``auto_vacuum = INCREMENTAL``
    mode, so its free pages can't be reclaimed this way. Stops at the time budget with free pages
    left; the next call continues from there. Does not checkpoint; the main file only shrinks once
    the WAL is checkpointed.
    """
    deadline = time.monotonic() + FREE_PAGE_RECLAIM_BUDGET_SECONDS
    start = remaining = await get_freelist_count(db)
    while remaining > 0:
        await run_incremental_vacuum(db, min(remaining, FREE_PAGE_RECLAIM_CHUNK_PAGES))
        after = await get_freelist_count(db)
        if after >= remaining:  # nothing freed: auto_vacuum isn't INCREMENTAL
            return FreePageReclaim(start - after, after)
        remaining = after
        if time.monotonic() >= deadline:
            break
    return FreePageReclaim(start - remaining, remaining)
