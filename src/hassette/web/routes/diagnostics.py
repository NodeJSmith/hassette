"""What happened to Hassette itself, for the Diagnostics page."""

from fastapi import APIRouter
from hassette_wire import DiagnosticsHistoryResponse, ProblemCode

from hassette.web.dependencies import SinceQuery, TelemetryDep
from hassette.web.errors import problem_responses
from hassette.web.routes.timeline import UntilQuery

router = APIRouter(prefix="/diagnostics", tags=["diagnostics"])


@router.get(
    "/history",
    response_model=DiagnosticsHistoryResponse,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def get_diagnostics_history(
    telemetry: TelemetryDep, since: SinceQuery = None, until: UntilQuery = None
) -> DiagnosticsHistoryResponse:
    """Return the range's restarts, lost Home Assistant connections, service failures and freezes."""
    freezes, freeze_count = await telemetry.get_freezes(since=since, until=until)
    return DiagnosticsHistoryResponse(
        restarts=await telemetry.get_restarts(since=since, until=until),
        outages=await telemetry.get_connection_outages(since=since, until=until),
        service_failures=await telemetry.get_service_failures(since=since, until=until),
        freezes=freezes,
        freeze_count=freeze_count,
    )
