"""Routing for a service's failure after its handoff to ``serve()`` (spec 134 D8, D14).

Nothing on the report path awaits; the CRASHED event send is spawned, not awaited.
"""

import typing

from hassette_wire import ResourceStatus

from hassette.events import HassetteServiceEvent
from hassette.exceptions import ServeEndedError
from hassette.resources.lifecycle import is_top_level, request_shutdown
from hassette.utils.exception_utils import failure_type_name

if typing.TYPE_CHECKING:
    from hassette.core.core import Hassette
    from hassette.resources.service import Service


def route_service_failure(hassette: "Hassette", service: "Service", exc: BaseException) -> None:
    """Route a reported failure: a required service's ends the process, an optional one's is reported once.

    A report arriving once shutdown was requested, or once a fatal reason is latched, is reported and not
    escalated, so a clean stop still exits 0. A failed optional service is left dead in place. The failure goes
    through ``Hassette.report_failure``, after any escalation, with the routing decision as a note: one ERROR, or
    one WARNING carrying that note when ``serve()`` awaited a front door that failed (a ``ResourceFailedError``,
    whose ERROR the resource it started in already logged).
    """
    if hassette.shutdown_event.is_set() or hassette.fatal_shutdown_reason is not None:
        hassette.report_failure(
            service, exc, note=f"{service.role} '{service.class_name}' failed after shutdown began; not escalated"
        )
        return
    if service.required:
        escalate_service_failure(hassette, service, exc)
        return
    serve_task = service._optional_serve_task()
    serve_task_name = serve_task.get_name() if serve_task is not None else None
    pending = [name for name in service.task_bucket.pending_task_names() if name != serve_task_name]
    recovery = "a hassette restart" if is_top_level(service) else "reloading the app that owns it"
    note = (
        f"optional {service.role} '{service.unique_name}' stays down until {recovery} brings it back; "
        f"pending tasks: {', '.join(pending) or 'none'}"
    )
    hassette.report_failure(service, exc, note=note)


def escalate_service_failure(hassette: "Hassette", service: "Service", exc: BaseException) -> None:
    """End the process for a required service's failure: the one fatal exit route (spec 134 D14).

    Records the fatal reason in memory, requests shutdown so ``run_forever()`` owns the exit, and
    emits CRASHED as telemetry without awaiting it, so neither the bus nor the database can delay
    the exit. CRASHED here means "took the process down": the service's own status is still FAILED
    unless it raised a ``FatalError``. Teardown's session finalize writes the reason to the session
    record, best-effort.
    """
    if isinstance(exc, ServeEndedError):
        reason = f"{service.role} '{service.class_name}' serve() ended without shutdown"
    else:
        reason = f"{service.role} '{service.class_name}' crashed: {failure_type_name(exc)}"
    hassette.record_fatal_reason(reason)
    request_shutdown(hassette, reason)
    hassette.report_failure(service, exc, note=f"{reason}; shutting down Hassette")
    event = HassetteServiceEvent.from_service_status(
        resource_name=service.class_name,
        role=service.role,
        status=ResourceStatus.CRASHED,
        previous_status=service.status,
        exception=exc,
        top_level=is_top_level(service),
    )
    try:
        hassette.task_bucket.spawn(
            send_crashed_event(hassette, event), name=f"hassette:crashed_event:{service.class_name}"
        )
    except Exception as spawn_exc:
        hassette.logger.debug("Could not emit CRASHED for %s: %s", service.class_name, spawn_exc)


async def send_crashed_event(hassette: "Hassette", event: HassetteServiceEvent) -> None:
    """Send a CRASHED telemetry event, best-effort: teardown may cancel it, and a failed send is not an error."""
    try:
        await hassette.send_event(event)
    except Exception as exc:
        hassette.logger.debug("CRASHED event for %s not sent: %s", event.payload.data.resource_name, exc)
