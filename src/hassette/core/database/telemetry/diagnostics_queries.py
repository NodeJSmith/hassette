"""What happened to Hassette itself, read for the Diagnostics page.

A lost connection and a service failure are each stored as separate ``lifecycle_events`` rows for the start and
the end. They are paired here, at read time, within one session and in ``id`` order.
"""

import asyncio
import json
import time
from collections.abc import Mapping, Sequence
from itertools import groupby
from operator import itemgetter
from typing import TYPE_CHECKING, Any

from hassette_wire import (
    ConnectionOutage,
    Freeze,
    OutageEnding,
    ResourceStatus,
    ServiceFailure,
    ServiceFailureEnding,
    TimelineSessionStart,
)

from hassette.core.database.telemetry.blocking_findings import (
    all_apps_classifier,
    classifier_for_apps,
    decode_stacks,
    unattributed_reason,
)
from hassette.core.database.telemetry.helpers import (
    SQL_HANDLER_REF_COLUMNS,
    SQL_REGISTRATION_JOINS,
    SQL_SOURCE_TIER_APP,
    fetch_all_as_dicts,
    handler_ref,
)
from hassette.schemas.query_constants import MAX_QUERY_LIMIT
from hassette.schemas.timeline_filters import TimelineFilters
from hassette.types.enums import ConnectionState

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager
    from pathlib import PurePath

    import aiosqlite

_FAILED_STATUSES = (ResourceStatus.FAILED, ResourceStatus.CRASHED)

_SESSION_ROWS_QUERY = """
    SELECT le.session_id, le.from_status, le.to_status, le.details, le.ts, s.stopped_at
    FROM sessions s
    JOIN lifecycle_events le ON le.session_id = s.id AND le.kind = :kind
    WHERE (
        s.stopped_at IS NULL OR s.stopped_at >= :since
        OR EXISTS (SELECT 1 FROM lifecycle_events late WHERE late.session_id = s.id AND late.ts >= :since)
    ) AND s.started_at <= :until
    ORDER BY le.session_id, le.id
"""
"""One kind's rows from every session that overlaps the range, whole sessions so a pair that straddles an end of
the range is still paired. A crashed run's ``stopped_at`` is its last heartbeat, so its rows can be later."""

_FREEZE_WHERE = "be.tier = 'watchdog' AND be.detected_ts >= :since AND be.detected_ts <= :until"
"""Only the watchdog measures how long the loop was held."""


def session_end(rows: Sequence[Mapping[str, Any]]) -> float | None:
    """When the run these rows belong to ended, or ``None`` while it's running.

    A crashed run's ``stopped_at`` is its last heartbeat, which can precede what it recorded afterwards.
    """
    stopped_at = rows[-1]["stopped_at"]
    return None if stopped_at is None else max(stopped_at, rows[-1]["ts"])


def pair_outages(rows: Sequence[Mapping[str, Any]], *, now: float) -> list[ConnectionOutage]:
    """Turn one session's connection rows, in ``id`` order, into its lost connections.

    An outage starts when the state leaves ``connected`` and ends at the next ``connected``. A row whose
    ``from_status`` isn't the previous row's ``to_status`` marks a row that was never stored.
    """
    outages: list[ConnectionOutage] = []
    started: float | None = None
    cause: str | None = None
    rows_missing = retried = False
    previous: str | None = None

    def close(started: float, ended: float | None, ending: OutageEnding) -> ConnectionOutage:
        duration = None if rows_missing else max(0.0, (now if ended is None else ended) - started)
        return ConnectionOutage.model_validate(
            {
                "started_ts": started,
                "ended_ts": ended,
                "duration_seconds": duration,
                "ending": ending,
                "cause": cause,
                "rows_missing": rows_missing,
            }
        )

    for row in rows:
        row_gap = previous is not None and row["from_status"] != previous
        # The row says it left connected, or the one before it connected and the row for the drop is missing.
        left_connected = row["from_status"] == ConnectionState.CONNECTED or (
            row_gap and previous == ConnectionState.CONNECTED
        )
        previous = row["to_status"]
        if started is None:
            # A row that reaches connected ends nothing unless rows before it are missing. Then the drop and the
            # recovery are both this row: an outage of unknown length.
            if not left_connected or (row["to_status"] == ConnectionState.CONNECTED and not row_gap):
                continue
            started = float(row["ts"])
            cause, rows_missing, retried = None, row_gap, False
        else:
            rows_missing = rows_missing or row_gap
        cause = cause or json.loads(row["details"]).get("cause")
        if row["to_status"] == ConnectionState.CONNECTED:
            outages.append(close(started, row["ts"], "reconnected"))
            started = None
        elif row["to_status"] != ConnectionState.DISCONNECTED:
            retried = True

    if started is None:
        return outages
    stopped_at = session_end(rows)
    if stopped_at is None:
        outages.append(close(started, None, "still_down"))
    # Stopping Hassette closes the socket, which looks like a drop: one that was never retried and names no cause.
    elif retried or cause is not None or rows_missing:
        outages.append(close(started, stopped_at, "hassette_stopped"))
    return outages


def pair_service_failures(rows: Sequence[Mapping[str, Any]], *, now: float) -> list[ServiceFailure]:
    """Turn one session's service rows, in ``id`` order, into each service's failures.

    A failure keeps its first error, and the worst status it reached.
    """
    open_failures: dict[str, dict[str, Any]] = {}
    failures: list[ServiceFailure] = []

    def close(failure: dict[str, Any], ended: float | None, ending: ServiceFailureEnding) -> ServiceFailure:
        duration = max(0.0, (now if ended is None else ended) - failure["started_ts"])
        return ServiceFailure.model_validate(
            {**failure, "ended_ts": ended, "duration_seconds": duration, "ending": ending}
        )

    for row in rows:
        details = json.loads(row["details"])
        service = details["service"]
        if row["to_status"] in _FAILED_STATUSES:
            failure = open_failures.setdefault(
                service,
                {
                    "service": service,
                    "started_ts": row["ts"],
                    "status": row["to_status"],
                    "error": details.get("error"),
                    "exception_type": details.get("exception_type"),
                },
            )
            if row["to_status"] == ResourceStatus.CRASHED:
                failure["status"] = ResourceStatus.CRASHED
        elif service in open_failures:
            failures.append(close(open_failures.pop(service), row["ts"], "recovered"))

    if open_failures:
        stopped_at = session_end(rows)
        ending: ServiceFailureEnding = "still_down" if stopped_at is None else "hassette_stopped"
        failures.extend(close(failure, stopped_at, ending) for failure in open_failures.values())
    return failures


class DiagnosticsQueriesMixin:
    """Diagnostics history queries, mixed into TelemetryQueryService."""

    if TYPE_CHECKING:
        # Provided by TelemetryQueryService; declared for type narrowing within the mixin.
        execute: "Callable[..., AbstractAsyncContextManager[aiosqlite.Cursor]]"
        app_dirs: "Callable[[], dict[str, PurePath]]"
        timeline_session_starts: "Callable[..., Any]"

    async def get_restarts(self, *, since: float | None, until: float | None) -> list[TimelineSessionStart]:
        """Each start in the range that followed an earlier run, newest first."""
        filters = TimelineFilters(since=since, until=until, show=("restart",))
        return [entry for _, entry in await self.timeline_session_starts(filters, None, MAX_QUERY_LIMIT)]

    async def session_rows(self, kind: str, *, since: float | None, until: float | None) -> list[dict[str, Any]]:
        """One kind's ``lifecycle_events`` rows from every session overlapping the range."""
        params = {"kind": kind, "since": since or 0.0, "until": time.time() if until is None else until}
        return await fetch_all_as_dicts(self.execute(_SESSION_ROWS_QUERY, params))

    async def get_connection_outages(self, *, since: float | None, until: float | None) -> list[ConnectionOutage]:
        """Lost connections that overlap the range, newest first."""
        rows = await self.session_rows("connection", since=since, until=until)
        now = time.time()
        outages = [
            outage
            for _, session in groupby(rows, key=itemgetter("session_id"))
            for outage in pair_outages(list(session), now=now)
            if overlaps(outage.started_ts, outage.ended_ts, since, until)
        ]
        return sorted(outages, key=lambda outage: outage.started_ts, reverse=True)

    async def get_service_failures(self, *, since: float | None, until: float | None) -> list[ServiceFailure]:
        """Service failures that overlap the range, newest first."""
        rows = await self.session_rows("service", since=since, until=until)
        now = time.time()
        failures = [
            failure
            for _, session in groupby(rows, key=itemgetter("session_id"))
            for failure in pair_service_failures(list(session), now=now)
            if overlaps(failure.started_ts, failure.ended_ts, since, until)
        ]
        return sorted(failures, key=lambda failure: failure.started_ts, reverse=True)

    async def get_freezes(self, *, since: float | None, until: float | None) -> tuple[list[Freeze], int]:
        """The newest freezes in the range, and how many there are in all."""
        params = {"since": since or 0.0, "until": time.time() if until is None else until, "limit": MAX_QUERY_LIMIT}
        [count] = await fetch_all_as_dicts(
            self.execute(f"SELECT COUNT(*) AS total FROM blocking_events be WHERE {_FREEZE_WHERE}", params)
        )
        query = f"""
            SELECT be.id, be.detected_ts, be.stall_duration_ms, be.app_key, be.instance_name, be.reason, be.frames,
                   be.source_tier = {SQL_SOURCE_TIER_APP} AS attributed, {SQL_HANDLER_REF_COLUMNS}
            FROM blocking_events be
            LEFT JOIN executions e ON e.execution_id = be.execution_id
            {SQL_REGISTRATION_JOINS}
            WHERE {_FREEZE_WHERE}
            ORDER BY be.detected_ts DESC, be.id DESC
            LIMIT :limit
        """
        rows = await fetch_all_as_dicts(self.execute(query, params))
        # Decoding and classifying stacks is CPU work, kept off the event loop the watchdog is measuring.
        return await asyncio.to_thread(freezes_from_rows, rows, self.app_dirs()), count["total"]


def freezes_from_rows(rows: list[dict[str, Any]], app_dirs: "Mapping[str, PurePath]") -> list[Freeze]:
    """Build each freeze, picking the innermost app-code frame out of its stack."""
    for_app = classifier_for_apps(app_dirs)
    any_app = all_apps_classifier(app_dirs)
    freezes: list[Freeze] = []
    for row, frames in zip(rows, decode_stacks(rows, id_field="id"), strict=True):
        attributed = bool(row["attributed"])
        classifier = for_app(row["app_key"]) if attributed else any_app
        index = classifier.find_call_site(frames)
        reason = None if attributed else unattributed_reason(row["reason"])
        duration_ms = row["stall_duration_ms"]
        freezes.append(
            Freeze(
                ts=row["detected_ts"],
                duration_seconds=None if duration_ms is None else duration_ms / 1000,
                app_key=row["app_key"] if attributed else None,
                instance_name=row["instance_name"] if attributed else None,
                handler=handler_ref(row) if attributed else None,
                reason=reason,
                app_frame=None if index is None else classifier.ref(frames[index]),
                stack=frames,
            )
        )
    return freezes


def overlaps(started: float, ended: float | None, since: float | None, until: float | None) -> bool:
    """Whether a span, open-ended while ``ended`` is None, shares any time with the range."""
    if until is not None and started > until:
        return False
    return since is None or ended is None or ended >= since
