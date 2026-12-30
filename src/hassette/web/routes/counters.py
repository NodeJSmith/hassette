"""What Hassette counted about itself, over time."""

from typing import Annotated

from fastapi import APIRouter, Query
from hassette_wire import CounterHistoryResponse, CounterSlice, CounterTotal, ProblemCode

from hassette.pipeline_counters import CounterKind, PipelineCounter
from hassette.web.dependencies import HassetteDep, SinceQuery, TelemetryDep, UntilQuery
from hassette.web.errors import problem_responses

router = APIRouter(tags=["diagnostics"])

SHOWN_COUNTERS = {counter.id: counter for counter in PipelineCounter if counter.description is not None}
"""The counters users are shown, by the id stored in ``counter_slices``."""


@router.get(
    "/diagnostics/counters",
    response_model=CounterHistoryResponse,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def get_counter_history(
    hassette: HassetteDep,
    telemetry: TelemetryDep,
    since: SinceQuery = None,
    until: UntilQuery = None,
    current_session: Annotated[bool, Query(description="Only what was counted since Hassette last started.")] = False,
) -> CounterHistoryResponse:
    """Return every loss and failure counter with its count and saved time slices for the range.

    Counts are saved in the background, so the newest can take half a minute to show.
    """
    session_id = hassette.try_session_id() if current_session else None
    no_session_yet = current_session and session_id is None
    slices: list[CounterSlice] = []
    if not no_session_yet:
        rows = await telemetry.get_counter_slices(since=since, until=until, session_id=session_id)
        slices = [row for row in rows if row.counter in SHOWN_COUNTERS]

    totals = dict.fromkeys(SHOWN_COUNTERS, 0)
    for row in slices:
        totals[row.counter] += row.count

    counters = [
        CounterTotal(
            counter=counter_id,
            part=description.subject.part,
            name=description.subject.name,
            meaning=description.subject.meaning,
            reason=description.why,
            kind="failure" if counter.kind is CounterKind.FAILURE else "loss",
            count=totals[counter_id],
        )
        for counter_id, counter in SHOWN_COUNTERS.items()
        if (description := counter.description) is not None
    ]
    return CounterHistoryResponse(counters=counters, slices=slices)
