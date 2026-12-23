"""Pins every field of the records for predicates that skip or raise, which bypass ``CommandExecutor._execute()``."""

from types import SimpleNamespace
from typing import Any

import pytest
from hassette_wire import ExecutionStatus

from hassette.core import execution_record_builder
from hassette.core.execution_record import ExecutionRecord
from hassette.core.execution_record_builder import (
    TriggerRecordFields,
    build_predicate_error_record,
    build_skipped_job_record,
)
from tests.support.factories import make_scheduled_job

NOW = 1_000.5
START_TS = 1_000.0

TRIGGER_FIELDS: TriggerRecordFields = {
    "trigger_context_id": "ctx-1",
    "trigger_origin": "LOCAL",
    "trigger_parent_id": None,
    "trigger_topic": "hass.event.state_changed",
    "trigger_entity_id": "light.office",
    "trigger_old_value": "off",
    "trigger_new_value": "on",
}


@pytest.fixture(autouse=True)
def frozen_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(execution_record_builder, "time", SimpleNamespace(time=lambda: NOW))


@pytest.mark.parametrize(
    ("kind", "listener_id", "job_id", "trigger_fields"),
    [("handler", 7, None, TRIGGER_FIELDS), ("job", None, 8, None)],
)
def test_predicate_error_record_fields(
    kind: Any, listener_id: int | None, job_id: int | None, trigger_fields: TriggerRecordFields | None
) -> None:
    record = build_predicate_error_record(
        kind=kind,
        listener_id=listener_id,
        job_id=job_id,
        app_key="my_app",
        source_tier="framework",
        session_id=42,
        start_ts=START_TS,
        exc=ValueError("boom"),
        error_traceback="formatted traceback",
        execution_id="exec-1",
        trigger_fields=trigger_fields,
    )

    expected_trigger: dict[str, Any] = {**trigger_fields} if trigger_fields is not None else {}
    assert record == ExecutionRecord(
        kind=kind,
        listener_id=listener_id,
        job_id=job_id,
        session_id=42,
        execution_start_ts=START_TS,
        duration_ms=500.0,
        status=ExecutionStatus.ERROR,
        app_key="my_app",
        source_tier="framework",
        error_type="ValueError",
        error_message="boom",
        error_traceback="formatted traceback",
        execution_id="exec-1",
        **expected_trigger,
    )


def test_skipped_job_record_fields() -> None:
    job = make_scheduled_job(db_id=8)
    job.app_key = "my_app"
    job.source_tier = "framework"

    record = build_skipped_job_record(job, session_id=None)

    assert record.execution_id
    assert record == ExecutionRecord(
        kind="job",
        job_id=8,
        session_id=None,
        execution_start_ts=NOW,
        duration_ms=0.0,
        status=ExecutionStatus.SKIPPED,
        app_key="my_app",
        source_tier="framework",
        execution_id=record.execution_id,
    )
