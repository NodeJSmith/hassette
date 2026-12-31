"""Telemetry query constants shared between core and web.

Extracted from ``hassette.core.database.telemetry.helpers`` so that ``hassette.web``
can import them without a ``web → core`` dependency.
"""

DEFAULT_QUERY_LIMIT = 50
"""Default row cap for telemetry list queries. Single source of truth across query modules."""

MAX_QUERY_LIMIT = 500
"""Upper bound on the row cap a client may request for telemetry list queries."""

MAX_LOG_LIMIT = 2000
"""Upper bound on the row cap a client may request of `/logs/recent` and `/logs`."""

DEFAULT_SPARKLINE_BUCKETS = 12
"""Default number of time buckets for per-app activity sparklines."""

RECENT_LOGS_DEFAULT_LIMIT = 100
"""Default number of log records `/logs/recent` returns when the client omits `limit`."""

LOG_PAGE_DEFAULT_LIMIT = 200
"""Default number of log records one page of `/logs` holds."""

EXECUTION_DETAIL_DEFAULT_LIMIT = 500
"""Default number of log records, and separately of API writes, `/executions/{execution_id}` returns without `limit`."""

APP_RUN_CALL_LIMIT = 100
"""Most calls listed for one run in the app grid and the timeline."""

TIMELINE_DEFAULT_LIMIT = 100
"""Default number of entries one ``/timeline`` page holds."""

__all__ = [
    "APP_RUN_CALL_LIMIT",
    "DEFAULT_QUERY_LIMIT",
    "DEFAULT_SPARKLINE_BUCKETS",
    "EXECUTION_DETAIL_DEFAULT_LIMIT",
    "LOG_PAGE_DEFAULT_LIMIT",
    "MAX_LOG_LIMIT",
    "MAX_QUERY_LIMIT",
    "RECENT_LOGS_DEFAULT_LIMIT",
    "TIMELINE_DEFAULT_LIMIT",
]
