"""Size-limit failsafe for ``DatabaseService``, as a mixin."""

import sqlite3
import time
import typing
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import aiosqlite

from hassette.core.database.retention_targets import (
    _FAILSAFE_TABLES,
    RUNS_AND_CALLS_PRIORITY,
    RetentionTarget,
    build_filter_where,
)
from hassette.core.database.sql import (
    CLEANUP_PROGRESS_LOG_INTERVAL,
    SQL_BEGIN,
    get_live_data_mb,
    reclaim_free_pages,
    safe_rollback,
)
from hassette.core.database.telemetry.helpers import SQL_SOURCE_TIER_APP, STORAGE_ERRORS
from hassette.core.database.telemetry.lifecycle_rows import CLEANUP_KIND, CleanupDetails
from hassette.utils.aiosqlite_utils import CHECKPOINT_TRUNCATE_SQL, checkpoint_blocked

if typing.TYPE_CHECKING:
    import logging
    from collections.abc import Callable, Coroutine, Sequence

    from hassette import Hassette
    from hassette.core.database.write_queue import WriteQueue


UNSAVED_RUN_GRACE_SECONDS = 3600.0
"""How long a call is kept for a run that isn't saved. A run is saved when it ends, after the calls it made."""


async def _execute_failsafe_delete(
    db: aiosqlite.Connection,
    target: RetentionTarget,
    *,
    batch_limit: int,
) -> int:
    """Delete the oldest ``batch_limit`` rows in ``target.table`` for the size failsafe.

    Rows are filtered by the target's ``source_tier`` and ``level`` when set.

    Each statement autocommits (the write connection is ``isolation_level=None``), so there is no
    transaction to commit.
    """
    where_clause, params = build_filter_where(target)
    cursor = await db.execute(
        f"DELETE FROM {target.table} WHERE id IN "
        f"(SELECT id FROM {target.table} {where_clause}ORDER BY {target.timestamp_col} ASC LIMIT ?)",
        [*params, batch_limit],
    )
    return cursor.rowcount or 0


@dataclass(frozen=True, slots=True)
class RunsAndCallsBatch:
    """What one ``delete_runs_and_calls`` batch did."""

    runs: int = 0
    calls: int = 0
    cleanup_row_id: int | None = None
    """The cleanup row that records it; pass it to the next batch. ``None`` when nothing has been deleted yet, or
    there has never been a session for the row to belong to."""


async def delete_runs_and_calls(
    db: aiosqlite.Connection, *, batch_limit: int, cleanup_row_id: int | None
) -> RunsAndCallsBatch:
    """Delete the oldest app runs with their calls, and record how far back that reached.

    Takes everything up to the time of the ``batch_limit``-th oldest run or call, whichever is earlier, so neither
    kind is removed faster than its age. A deleted run's later calls go with it.

    The caller owns the transaction, which keeps the rows and the record of their removal in step.

    Args:
        db: The write connection, with a transaction open.
        batch_limit: How many runs, and how many calls, the cutoff may cover.
        cleanup_row_id: The row an earlier batch of the same cleanup wrote, which is moved on instead of adding one.
    """
    grace_cutoff = time.time() - UNSAVED_RUN_GRACE_SECONDS
    cutoff = await runs_and_calls_cutoff(db, batch_limit, grace_cutoff)
    if cutoff is None:
        return RunsAndCallsBatch(cleanup_row_id=cleanup_row_id)
    old_runs = f"source_tier = {SQL_SOURCE_TIER_APP} AND execution_start_ts <= ?"
    of_old_runs = await db.execute(
        f"DELETE FROM api_writes WHERE execution_id IN (SELECT execution_id FROM executions WHERE {old_runs})",
        (cutoff,),
    )
    runs = await db.execute(f"DELETE FROM executions WHERE {old_runs}", (cutoff,))
    # Made outside any run, or by one that was never saved. A recent one's run may still be going.
    of_no_run = await db.execute(
        "DELETE FROM api_writes WHERE sent_ts <= :cutoff AND (execution_id IS NULL OR sent_ts <= :grace_cutoff) "
        "AND NOT EXISTS (SELECT 1 FROM executions e WHERE e.execution_id = api_writes.execution_id)",
        {"cutoff": cutoff, "grace_cutoff": grace_cutoff},
    )
    calls = of_old_runs.rowcount + of_no_run.rowcount
    if runs.rowcount or calls:
        cleanup_row_id = await record_cleanup(db, CleanupDetails(runs_before=cutoff), cleanup_row_id)
    return RunsAndCallsBatch(runs=runs.rowcount, calls=calls, cleanup_row_id=cleanup_row_id)


async def runs_and_calls_cutoff(db: aiosqlite.Connection, batch_limit: int, grace_cutoff: float) -> float | None:
    """The time up to which one batch deletes, or ``None`` when there are no app runs or calls to delete.

    Calls after ``grace_cutoff`` whose run isn't saved are kept, so they don't count here.
    """
    runs = f"SELECT execution_start_ts AS ts FROM executions WHERE source_tier = {SQL_SOURCE_TIER_APP}"
    calls = (
        "SELECT sent_ts AS ts FROM api_writes w WHERE execution_id IS NULL OR sent_ts <= :grace_cutoff "
        "OR EXISTS (SELECT 1 FROM executions e WHERE e.execution_id = w.execution_id)"
    )
    cutoff = await fetch_time(
        db,
        f"SELECT MIN(ts) FROM (SELECT * FROM ({runs} ORDER BY ts LIMIT 1 OFFSET :skip) "
        f"UNION ALL SELECT * FROM ({calls} ORDER BY ts LIMIT 1 OFFSET :skip))",
        {"skip": batch_limit - 1, "grace_cutoff": grace_cutoff},
    )
    if cutoff is not None:
        return cutoff
    # Fewer than a batch of each: take them all.
    return await fetch_time(
        db,
        f"SELECT MAX(ts) FROM (SELECT MAX(ts) AS ts FROM ({runs}) UNION ALL SELECT MAX(ts) FROM ({calls}))",
        {"grace_cutoff": grace_cutoff},
    )


async def fetch_time(db: aiosqlite.Connection, sql: str, params: Mapping[str, object]) -> float | None:
    """Return the one value ``sql`` selects."""
    cursor = await db.execute(sql, params)
    row = await cursor.fetchone()
    await cursor.close()
    return None if row is None else row[0]


async def record_cleanup(db: aiosqlite.Connection, details: CleanupDetails, row_id: int | None) -> int | None:
    """Write a cleanup's ``lifecycle_events`` row, or move ``row_id`` on to ``details``. Returns the row's id.

    A row never moves back: a run or call saved late can be older than what an earlier batch already reached.

    Belongs to the newest session, which at startup is the previous process's.
    """
    params = {"details": details.model_dump_json(), "ts": time.time()}
    if row_id is not None:
        await db.execute(
            "UPDATE lifecycle_events SET details = :details, ts = :ts "
            "WHERE id = :id AND json_extract(details, '$.runs_before') < :runs_before",
            {**params, "id": row_id, "runs_before": details.runs_before},
        )
        return row_id
    cursor = await db.execute(
        "INSERT INTO lifecycle_events (session_id, kind, to_status, details, ts) "
        "SELECT id, :kind, 'removed', :details, :ts FROM sessions ORDER BY id DESC LIMIT 1",
        {**params, "kind": CLEANUP_KIND},
    )
    return cursor.lastrowid if cursor.rowcount > 0 else None


class WalCheckpointBlockedError(sqlite3.OperationalError):
    """``wal_checkpoint(TRUNCATE)`` was blocked by a reader or writer (SQLITE_BUSY)."""


async def truncate_wal(db: aiosqlite.Connection) -> None:
    """Run ``PRAGMA wal_checkpoint(TRUNCATE)``, raising if it was blocked.

    A blocked checkpoint doesn't raise on its own (see ``checkpoint_blocked()``), so this raises
    ``WalCheckpointBlockedError`` for it, letting callers treat it like any other failure.
    """
    cursor = await db.execute(CHECKPOINT_TRUNCATE_SQL)
    row = await cursor.fetchone()
    await cursor.close()
    if checkpoint_blocked(row):
        raise WalCheckpointBlockedError(f"wal_checkpoint(TRUNCATE) busy or failed: {row}")


class DatabaseSizeFailsafeMixin:
    """Size-failsafe methods of ``DatabaseService``; reads the host attributes declared below."""

    hassette: "Hassette"
    logger: "logging.Logger"
    _consecutive_size_triggers: int
    _consecutive_exhaustion_triggers: int
    write_queue: "WriteQueue"
    db: aiosqlite.Connection
    enqueue_if_ready: "Callable[[Callable[[], Coroutine[Any, Any, Any]]], bool]"

    async def get_live_data_size_mb(self) -> float:
        """Return the size of the database's in-use pages in megabytes -- the size the failsafe limits.

        Also the seam the failsafe tests patch to script the size the failsafe sees.
        """
        return await get_live_data_mb(self.db)

    async def read_live_data_mb_or_none(self) -> float | None:
        """Return ``get_live_data_size_mb()``, or None (logged) if reading it failed."""
        try:
            return await self.get_live_data_size_mb()
        except STORAGE_ERRORS:
            self.logger.exception("Size failsafe: reading live data size failed")
            return None

    async def shrink_database_file(self) -> None:
        """Best-effort: return free pages to the filesystem and truncate the WAL after rows were deleted.

        Deleting rows only moves their pages to the free list. Reclaiming them shrinks the file only
        on an ``auto_vacuum = INCREMENTAL`` database (every database the current migration runner
        creates); old ``auto_vacuum = NONE`` files keep their free pages on disk, which is fine
        because the limit is on live data. Unlike the app store's ``clear()``, this doesn't use a full
        ``VACUUM``: that rewrites the whole telemetry database while holding the write queue.

        Each step is isolated and its outcome never feeds back into the failsafe's decision. A
        blocked WAL checkpoint (a long-lived reader) is expected and logged without a traceback.
        """
        try:
            reclaim = await reclaim_free_pages(self.db)
        except STORAGE_ERRORS:
            self.logger.exception("Size failsafe: free-page reclaim failed after deleting rows")
        else:
            if reclaim.reclaimed > 0:
                self.logger.info(
                    "Size failsafe: reclaimed %d free pages (%d remaining)", reclaim.reclaimed, reclaim.remaining
                )
        try:
            await truncate_wal(self.db)
        except WalCheckpointBlockedError:
            self.logger.warning(
                "Size failsafe: WAL checkpoint blocked after deleting rows; the WAL stays until next time"
            )
        except STORAGE_ERRORS:
            self.logger.exception("Size failsafe: WAL checkpoint failed after deleting rows")

    async def delete_failsafe_batch(
        self, group: "Sequence[RetentionTarget]", batch_limit: int, cleanup_row_id: int | None
    ) -> tuple[Mapping[str, int], int | None]:
        """Delete one batch of a tier's oldest rows.

        Returns:
            The rows deleted by ``failsafe_label``, and the id of this cleanup's row, if it has one.
        """
        if group[0].priority != RUNS_AND_CALLS_PRIORITY:
            (target,) = group
            return {target.failsafe_label: await _execute_failsafe_delete(self.db, target, batch_limit=batch_limit)}, (
                cleanup_row_id
            )
        labels = {target.table: target.failsafe_label for target in group}
        try:
            await self.db.execute(SQL_BEGIN)
            batch = await delete_runs_and_calls(self.db, batch_limit=batch_limit, cleanup_row_id=cleanup_row_id)
            await self.db.commit()
        except Exception:
            await safe_rollback(self.db, self, "the size failsafe")
            raise
        return {labels["executions"]: batch.runs, labels["api_writes"]: batch.calls}, batch.cleanup_row_id

    async def _check_size_failsafe(self) -> None:
        """Delete oldest records while live data exceeds the configured size limit.

        Every size decision uses live data (in-use pages, see ``get_live_data_size_mb()``), which
        drops as soon as a DELETE commits. Free pages and the WAL are not counted, so a database
        that is oversized on disk only because of them loses no rows, whatever its ``auto_vacuum``
        mode. After a cycle that deleted rows, ``shrink_database_file()`` reclaims the free pages
        and truncates the WAL on a best-effort basis; its outcome never affects the decision.

        Iterates _FAILSAFE_TABLES grouped by priority (lower priority number = deleted
        first) -- targets marked ``failsafe_exempt`` are never touched here, no matter how far
        over the limit the database is. App runs and their calls share a tier and are deleted
        together, by ``delete_runs_and_calls()``; every other tier is one target. Its ``source_tier``
        and ``level`` filters (when set) are applied inside the inner SELECT so each tier's own
        oldest-N rows are deleted, not the globally-oldest N rows filtered down afterward. The
        process stops as soon as live data falls within the limit.

        ``max_iterations`` is a single budget shared across the whole run, not a per-tier
        allowance -- each tier only gets whatever iterations remain after higher-priority
        tiers have spent theirs. The budget is spent only by a batch that actually deletes rows,
        so an always-empty higher-priority tier can't starve lower-priority tiers of budget.

        If a tier's iteration loop runs out of its share of the budget without naturally draining,
        the tier is only treated as capped after probing whether it still has matching rows (an
        exact-boundary final batch can drain the tier while the database stays oversized purely
        because of lower-priority tiers). When the probe confirms rows remain, the run stops
        instead of advancing to a lower-priority tier, so app-tier data isn't deleted while a
        higher-priority backlog remains. The next cleanup cycle retries the capped tier first.

        A DELETE failure on one priority tier is logged with the target's ``failsafe_label``,
        live data size, and limit, then skipped -- subsequent, lower-priority tiers still run. The
        failed tier retries on the next cleanup cycle. A stale-row probe failure is isolated the
        same way. A failed live-size read inside the tier loop is logged and ends the run; if the
        last successful reading was over the limit, the end-of-run WARNING names it as a cause.

        ``_consecutive_exhaustion_triggers`` is only incremented when every tier genuinely
        drained (no capped tier, no tier failure, no failed size read) and live data is still over
        the limit. A cycle that stopped early on a capped tier or a failed size read, or skipped a
        tier after a failure, resets it to 0, so a later genuinely-exhausted cycle reports a fresh
        streak. A WARNING is logged for every over-limit cycle, naming every cause that applied.
        """
        config = self.hassette.config.database
        max_size_mb = config.max_size_mb
        if max_size_mb == 0:
            return

        live_mb = await self.get_live_data_size_mb()
        if live_mb <= max_size_mb:
            self._consecutive_size_triggers = 0
            self._consecutive_exhaustion_triggers = 0
            return

        self._consecutive_size_triggers += 1
        if self._consecutive_size_triggers > 1:
            self.logger.warning(
                "Size failsafe triggered %d consecutive times (live data %.1f MB > %.1f MB limit)",
                self._consecutive_size_triggers,
                live_mb,
                max_size_mb,
            )

        db = self.db
        total_deleted_by_label: dict[str, int] = {t.failsafe_label: 0 for t in _FAILSAFE_TABLES}
        batch_limit = config.size_failsafe_delete_batch
        max_iterations = config.size_failsafe_max_iterations

        priorities = sorted({t.priority for t in _FAILSAFE_TABLES})
        capped_tier_label: str | None = None
        any_tier_incomplete = False
        iterations_used = 0
        size_read_failed = False  # ends the run, but still shrink and report below
        cleanup_row_id: int | None = None
        for priority in priorities:
            group = [t for t in _FAILSAFE_TABLES if t.priority == priority]
            group_label = ", ".join(t.failsafe_label for t in group)
            capped_early = False

            # max_iterations is a shared per-run budget, not a per-tier one -- each tier
            # only gets whatever's left after higher-priority tiers already spent theirs.
            remaining_iterations = max_iterations - iterations_used
            for iteration in range(1, remaining_iterations + 1):
                if iteration % CLEANUP_PROGRESS_LOG_INTERVAL == 0:
                    self.logger.info(
                        "Size failsafe in progress: %s — tier iteration %d, live data %.1f MB (limit %.1f MB)",
                        group_label,
                        iteration,
                        live_mb,
                        max_size_mb,
                    )
                try:
                    deleted, cleanup_row_id = await self.delete_failsafe_batch(group, batch_limit, cleanup_row_id)
                except STORAGE_ERRORS:
                    # Stop retrying this tier and move on to the next instead of aborting the whole
                    # failsafe run. The next cleanup cycle retries it from scratch. Nothing of the
                    # failed batch was deleted.
                    self.logger.exception(
                        "Size failsafe failed for %s (live data %.1f MB > %.1f MB limit)",
                        group_label,
                        live_mb,
                        max_size_mb,
                    )
                    any_tier_incomplete = True
                    break
                self.write_queue.record_progress()  # the batch is committed
                for label, count in deleted.items():
                    total_deleted_by_label[label] += count

                if any(deleted.values()):
                    iterations_used += 1
                else:
                    # An empty tier (already fully drained by an earlier cycle) costs nothing —
                    # only a batch that actually deletes rows spends the shared budget. Without
                    # this, an always-empty higher-priority tier would spend one iteration every
                    # single cycle just confirming it's still empty, permanently starving
                    # lower-priority tiers of budget they'd otherwise get (catastrophically so at
                    # size_failsafe_max_iterations=1, where that confirmation alone eats the
                    # entire run).
                    break

                measured = await self.read_live_data_mb_or_none()
                if measured is None:
                    size_read_failed = True
                    break
                live_mb = measured
                if live_mb <= max_size_mb:
                    break
            else:
                # Every iteration this tier got ran full-sized (or the shared budget was
                # already spent by a higher-priority tier, leaving remaining_iterations at 0),
                # but that doesn't prove this tier's own rows remain — the final full batch may
                # have drained this tier's last row while the database stays oversized only
                # because of other, lower-priority tiers. Probe before declaring this tier
                # capped; an unnecessary cap here would skip those other tiers unnecessarily.
                for target in group:
                    where_clause, stale_params = build_filter_where(target)
                    try:
                        # Closed before shrink_database_file() runs: an open read statement on this
                        # connection makes wal_checkpoint fail with "database table is locked".
                        stale_cursor = await db.execute(
                            f"SELECT 1 FROM {target.table} {where_clause}LIMIT 1", stale_params
                        )
                        try:
                            stale_row = await stale_cursor.fetchone()
                        finally:
                            await stale_cursor.close()
                    except STORAGE_ERRORS:
                        # No rollback: the probe is a plain SELECT, outside any transaction.
                        self.logger.exception(
                            "Size failsafe stale-row probe failed for %s (live data %.1f MB > %.1f MB limit)",
                            target.failsafe_label,
                            live_mb,
                            max_size_mb,
                        )
                        any_tier_incomplete = True
                        continue
                    if stale_row is not None:
                        capped_early = True
                        self.logger.warning(
                            "Size failsafe spent the run's shared budget of %d iterations with rows left in %s; "
                            "live data still %.1f MB (limit %.1f MB) — "
                            "stopping this cycle without touching lower-priority tiers; raise "
                            "database.size_failsafe_max_iterations or database.size_failsafe_delete_batch "
                            "to delete faster",
                            max_iterations,
                            group_label,
                            live_mb,
                            max_size_mb,
                        )
                        break

            if size_read_failed:
                break

            measured = await self.read_live_data_mb_or_none()
            if measured is None:
                size_read_failed = True
                break
            live_mb = measured
            if live_mb <= max_size_mb:
                break

            if capped_early:
                # The run's shared iteration budget is spent with rows left in this tier and live
                # data still over the limit — stop here rather than advancing to a lower-priority (more
                # valuable) tier. Advancing would let app-tier data get deleted while this
                # higher-priority tier still has a large backlog of its own, defeating the
                # priority ordering for exactly the high-volume scenario it exists to handle.
                # The next cleanup cycle starts again from the lowest priority number, so this
                # tier is retried first.
                capped_tier_label = group_label
                break

        # Every exit from the tier loop reaches here, including a stop after a failed size read.
        if any(total_deleted_by_label.values()):
            await self.shrink_database_file()

        deleted_summary = {label: count for label, count in total_deleted_by_label.items() if count > 0}
        if deleted_summary:
            parts = ", ".join(f"{count} {label}" for label, count in deleted_summary.items())
            self.logger.info("Size failsafe: deleted %s (live data %.1f MB remaining)", parts, live_mb)

        if live_mb > max_size_mb:
            if capped_tier_label is not None or any_tier_incomplete or size_read_failed:
                # Each of these causes breaks any exhaustion streak in progress — the next
                # genuinely-exhausted cycle must not report a count that spans across this
                # interruption. More than one can occur in the same cycle (e.g. an earlier tier's
                # DELETE failure, followed by the budget running out in a later tier) —
                # report every cause that applied instead of only the one checked first, so a
                # capped tier discovered after an earlier failure doesn't hide that failure from
                # the aggregate warning.
                self._consecutive_exhaustion_triggers = 0
                causes = []
                if any_tier_incomplete:
                    causes.append("one or more tiers failed and were skipped this cycle")
                if size_read_failed:
                    causes.append("reading the live data size failed, which ended the run")
                if capped_tier_label is not None:
                    causes.append(
                        f"the run's shared budget of {max_iterations} iterations was spent with rows left in "
                        f"{capped_tier_label} (lower-priority tiers were not touched this cycle)"
                    )
                self.logger.warning(
                    "Size failsafe stopped early: %s; live data still %.1f MB (limit %.1f MB) — retrying next cycle",
                    "; ".join(causes),
                    live_mb,
                    max_size_mb,
                )
            else:
                self._consecutive_exhaustion_triggers += 1
                self.logger.warning(
                    "Size failsafe exhausted all retention tiers %d consecutive time(s); "
                    "live data still %.1f MB (limit %.1f MB)",
                    self._consecutive_exhaustion_triggers,
                    live_mb,
                    max_size_mb,
                )
        else:
            self._consecutive_exhaustion_triggers = 0

    async def run_size_failsafe(self) -> bool:
        """Enqueue a size failsafe check; False if dropped (no database, or write queue full)."""
        return self.enqueue_if_ready(self._check_size_failsafe)
