"""Unit tests for web/mappers.py — domain-to-wire model conversions."""

import dataclasses
from typing import Any

import pytest
from hassette_wire import (
    AppInstance,
    AppListResponse,
    AppStatus,
    BackpressurePolicy,
    ConnectedData,
    ExecutionMode,
    ListenerSummary,
    LivenessResponse,
    ReadinessResponse,
    ResourceStatus,
    SystemStatusResponse,
)
from pydantic import ValidationError
from whenever import ZonedDateTime

from hassette.schemas.app_snapshots import AppManifestInfo, NeedsRestartInfo
from hassette.schemas.listener_models import ListenerSummaryRow
from hassette.schemas.live_counts import LiveCounts
from hassette.web.mappers import (
    app_instance_from,
    app_list_response_from,
    connected_data_from,
    listener_summary_from,
    readiness_response_from,
)
from tests.support.web_manifest_helpers import STUB_BOOT_ID, make_app_instance_info, make_full_snapshot, make_manifest
from tests.support.web_telemetry_helpers import make_listener_summary_row


def test_app_instance_from_copies_all_fields():
    """Every AppInstance field is copied from the source AppInstanceInfo by name."""
    info = make_app_instance_info(
        app_key="app_a",
        instance_name="app_a.2",
        class_name="MyApp",
        status=ResourceStatus.RUNNING,
        error_message="boom",
        error_traceback="tb",
        owner_id="owner-1",
    )

    result = app_instance_from(info)

    assert isinstance(result, AppInstance)
    assert result.app_key == "app_a"
    assert result.instance_name == "app_a.2"
    assert result.class_name == "MyApp"
    assert result.status is ResourceStatus.RUNNING
    assert result.error_message == "boom"
    assert result.error_traceback == "tb"
    assert result.owner_id == "owner-1"


def test_app_instance_from_ignores_source_error_attribute():
    """The source's ``error`` Exception attribute has no AppInstance field and is dropped."""
    info = dataclasses.replace(
        make_app_instance_info(
            app_key="app_a", instance_name="app_a.0", status=ResourceStatus.FAILED, error=Exception("boom")
        ),
        error=ValueError("kaboom"),
    )

    result = app_instance_from(info)

    assert not hasattr(result, "error")
    assert result.status is ResourceStatus.FAILED


def test_app_instance_from_carries_needs_restart_with_subsecond_flagged_at():
    """A flagged instance's record reaches the wire, ``flagged_at`` as epoch seconds with its fraction kept."""
    flagged_at = ZonedDateTime(2026, 10, 27, 12, 0, 0, nanosecond=250_000_000, tz="UTC")
    info = make_app_instance_info(
        needs_restart=NeedsRestartInfo(
            reason="1 task still pending", flagged_at=flagged_at, pending_tasks=("MyApp.poll",)
        )
    )

    result = app_instance_from(info)

    assert result.needs_restart is not None
    assert result.needs_restart.reason == "1 task still pending"
    assert result.needs_restart.pending_tasks == ["MyApp.poll"]
    assert result.needs_restart.flagged_at == pytest.approx(flagged_at.timestamp() + 0.25)


def test_app_instance_from_unflagged_has_no_needs_restart():
    assert app_instance_from(make_app_instance_info()).needs_restart is None


def test_listener_summary_row_fields_are_subset_of_wire_model():
    """Every ListenerSummaryRow field exists on ListenerSummary, with one documented exception.

    Guards the from_attributes mapper: a field added to ListenerSummaryRow but
    missing from ListenerSummary would silently drop instead of surfacing.
    ``entity_id`` is the one intentional exception — the mapper consumes it (falling
    back to the topic's last segment when unset) to populate ``target`` instead of
    copying it through 1:1.
    """
    consumed_by_mapper = {"entity_id"}
    summary_fields = set(ListenerSummaryRow.model_fields)
    wire_fields = set(ListenerSummary.model_fields)
    missing = summary_fields - wire_fields - consumed_by_mapper
    assert not missing, f"ListenerSummaryRow fields not present on ListenerSummary: {missing}"


def list_response(manifests: list[AppManifestInfo]) -> AppListResponse:
    """The listing ``app_list_response_from`` builds for ``manifests``, at a fixed boot and entity revision."""
    return app_list_response_from(make_full_snapshot(manifests), boot_id=STUB_BOOT_ID, entity_revision=0)


def test_app_list_response_from_builds_nested_instances():
    """Verify nested AppInstance objects are built correctly."""
    inst0 = make_app_instance_info(app_key="app_a", instance_name="app_a.0", status=ResourceStatus.RUNNING)
    inst1 = make_app_instance_info(app_key="app_a", instance_name="app_a.1", status=ResourceStatus.RUNNING)
    manifest = make_manifest("app_a", status=AppStatus.RUNNING, instances=[inst0, inst1])
    result = list_response([manifest])

    assert isinstance(result, AppListResponse)
    assert len(result.apps) == 1
    app_summary = result.apps[0]
    assert app_summary.app_key == "app_a"
    assert len(app_summary.instances) == 2
    assert app_summary.instances[0].app_key == "app_a"


def test_app_list_response_from_coerces_resource_status_enum():
    """AppInstanceInfo.status (ResourceStatus enum) → string in response."""
    inst = make_app_instance_info(app_key="app_a", instance_name="app_a.0", status=ResourceStatus.RUNNING)
    manifest = make_manifest("app_a", status=AppStatus.RUNNING, instances=[inst])
    result = list_response([manifest])

    assert result.apps[0].instances[0].status == ResourceStatus.RUNNING
    assert isinstance(result.apps[0].instances[0].status, str)


@pytest.mark.parametrize(
    ("manifest_kwargs", "response_attr", "expected"),
    [
        pytest.param({"status": AppStatus.STOPPED}, "status", "stopped", id="status_stopped"),
        pytest.param({"autostart": True}, "autostart", True, id="autostart_true"),
        pytest.param({"autostart": False}, "autostart", False, id="autostart_false"),
        pytest.param({"in_current_config": True}, "in_current_config", True, id="in_current_config_true"),
        pytest.param({"in_current_config": False}, "in_current_config", False, id="in_current_config_false"),
    ],
)
def test_app_list_response_from_passes_manifest_field_through(
    manifest_kwargs: dict[str, Any], response_attr: str, expected: bool | str
):
    """Single-value manifest fields are carried from AppManifestInfo to AppSummary.

    The ``status`` case also covers the AppStatus enum being coerced to its string value;
    the boolean cases are plain identity pass-through.
    """
    manifest = make_manifest("app_a", **manifest_kwargs)
    result = list_response([manifest])

    assert getattr(result.apps[0], response_attr) == expected


def test_app_list_response_from_preserves_counts():
    """Aggregate counts from AppFullSnapshot pass through."""
    manifests = [
        make_manifest("app_a", status=AppStatus.RUNNING),
        make_manifest("app_b", status=AppStatus.FAILED),
        make_manifest("app_c", status=AppStatus.STOPPED),
        make_manifest("app_d", status=AppStatus.DISABLED),
        make_manifest("app_e", status=AppStatus.BLOCKED),
    ]
    result = list_response(manifests)

    assert result.total == 5
    assert result.status_counts[AppStatus.RUNNING] == 1
    assert result.status_counts[AppStatus.FAILED] == 1
    assert result.status_counts[AppStatus.STOPPED] == 1
    assert result.status_counts[AppStatus.DISABLED] == 1
    assert result.status_counts[AppStatus.BLOCKED] == 1


def make_system_status(**overrides) -> SystemStatusResponse:
    defaults = {
        "status": "ok",
        "websocket_connected": True,
        "bootstrap_released": True,
        "uptime_seconds": 123.4,
        "entity_count": 42,
        "app_count": 3,
    }
    defaults.update(overrides)
    return SystemStatusResponse(**defaults)


def test_connected_data_from_uses_system_status_fields():
    """entity_count, app_count, and uptime_seconds come from SystemStatusResponse."""
    status = make_system_status(entity_count=100, app_count=5, uptime_seconds=300.0)

    result = connected_data_from(status, started_at=None)

    assert isinstance(result, ConnectedData)
    assert result.entity_count == 100
    assert result.app_count == 5
    assert result.uptime_seconds == 300.0


def test_connected_data_from_uptime_seconds_from_status():
    """uptime_seconds is derived from SystemStatusResponse, not a separate parameter."""
    status = make_system_status(uptime_seconds=42.5)

    result = connected_data_from(status, started_at=None)

    assert result.uptime_seconds == 42.5


def test_connected_data_from_carries_the_session_start() -> None:
    """started_at is the caller's session start, unchanged."""
    result = connected_data_from(make_system_status(), started_at=1700000000.25)

    assert result.started_at == 1700000000.25


def test_connected_data_from_no_session_id():
    """ConnectedData has no session_id field."""
    status = make_system_status()

    result = connected_data_from(status, started_at=None)

    assert not hasattr(result, "session_id")


def test_listener_summary_from_passes_through_last_error_traceback():
    """last_error_traceback from ListenerSummaryRow passes through to ListenerSummary."""
    traceback_text = "Traceback (most recent call last):\n  File test.py, line 1\nValueError: oops"
    summary = make_listener_summary_row(
        last_error_type="ValueError",
        last_error_message="oops",
        last_error_traceback=traceback_text,
    )

    result = listener_summary_from(summary)

    assert result.last_error_traceback == traceback_text


def test_listener_summary_from_none_traceback_when_no_error():
    """last_error_traceback is None when ListenerSummaryRow has no error."""
    summary = make_listener_summary_row()

    result = listener_summary_from(summary)

    assert result.last_error_traceback is None


def test_listener_summary_from_mode_passthrough():
    """Mode passes through from the DB summary to the response model."""
    summary = make_listener_summary_row(mode=ExecutionMode.QUEUED)

    result = listener_summary_from(summary)

    assert result.mode == "queued"


def test_listener_summary_from_thread_leaked_passthrough():
    """thread_leaked passes through from the DB summary to the response model (#1049 parity).

    Guards the listener-only mapper layer: a field added to ListenerSummaryRow but not copied
    here would be silently 0 in the API.
    """
    summary = make_listener_summary_row(thread_leaked=4)

    result = listener_summary_from(summary)

    assert result.thread_leaked == 4


def test_listener_summary_from_merges_live_counts_by_db_id():
    """suppressed/dropped/backpressure_dropped come from the live snapshot keyed by listener db_id."""
    summary = make_listener_summary_row(listener_id=42)

    result = listener_summary_from(summary, {42: LiveCounts(suppressed=3, dropped=5, backpressure_dropped=0)})

    assert result.suppressed_count == 3
    assert result.dropped_count == 5
    assert result.backpressure_dropped_count == 0


def test_listener_summary_from_defaults_counts_to_zero_when_no_live_guard():
    """A listener absent from the live snapshot (retired) reports zero counts."""
    summary = make_listener_summary_row(listener_id=42)

    result = listener_summary_from(summary, {99: LiveCounts(suppressed=1, dropped=1, backpressure_dropped=0)})

    assert result.suppressed_count == 0
    assert result.dropped_count == 0
    assert result.backpressure_dropped_count == 0


def test_listener_summary_from_backpressure_dropped_flows_into_backpressure_dropped_count():
    """backpressure_dropped > 0 on a live guard flows into backpressure_dropped_count; suppressed/dropped unchanged."""
    summary = make_listener_summary_row(listener_id=10)

    result = listener_summary_from(summary, {10: LiveCounts(suppressed=2, dropped=1, backpressure_dropped=7)})

    assert result.backpressure_dropped_count == 7
    assert result.suppressed_count == 2
    assert result.dropped_count == 1


def test_listener_summary_from_raises_on_wrong_typed_computed_value():
    """A bad live-counts value makes the constructor raise instead of silently passing through.

    ``model_copy(update=...)`` skips validation, so this only proves the current code path
    validates once the function builds via ``ListenerSummary(...)`` directly.
    """
    summary = make_listener_summary_row(listener_id=42)

    bad_counts = {
        42: LiveCounts(suppressed="not-a-number", dropped=0, backpressure_dropped=0)  # pyright: ignore[reportArgumentType]
    }
    with pytest.raises(ValidationError):
        listener_summary_from(summary, bad_counts)


def test_listener_summary_from_backpressure_passthrough():
    """Backpressure policy passes through from the DB summary to the response model."""
    summary = make_listener_summary_row(backpressure=BackpressurePolicy.DROP_NEWEST)

    result = listener_summary_from(summary)

    assert result.backpressure == "drop_newest"


def test_listener_summary_from_backpressure_defaults_to_block():
    """Backpressure defaults to 'block' when ListenerSummaryRow has no override."""
    summary = make_listener_summary_row()

    result = listener_summary_from(summary)

    assert result.backpressure == "block"


def test_listener_summary_from_min_max_none_passthrough():
    """min_duration_ms and max_duration_ms pass through as None (no invocations)."""
    summary = make_listener_summary_row(min_duration_ms=None, max_duration_ms=None)

    result = listener_summary_from(summary)

    assert result.min_duration_ms is None
    assert result.max_duration_ms is None


def test_listener_summary_from_min_max_numeric_passthrough():
    """min_duration_ms and max_duration_ms pass through as numeric values."""
    summary = make_listener_summary_row(min_duration_ms=5.0, max_duration_ms=100.0, total_invocations=3)

    result = listener_summary_from(summary)

    assert result.min_duration_ms == 5.0
    assert result.max_duration_ms == 100.0


def test_listener_summary_from_target_uses_entity_id_when_present():
    """Target is the entity ID for state/attribute listeners."""
    summary = make_listener_summary_row(entity_id="light.kitchen", topic="hass.event.state_changed")

    result = listener_summary_from(summary)

    assert result.target == "light.kitchen"


def test_listener_summary_from_target_falls_back_to_topic_last_segment():
    """Target falls back to the topic's last segment when entity_id is None (event listeners)."""
    summary = make_listener_summary_row(entity_id=None, topic="hassette.event.service_status")

    result = listener_summary_from(summary)

    assert result.target == "service_status"


# LivenessResponse and ReadinessResponse


def test_liveness_response_status_field_is_literal_live():
    """LivenessResponse constructed with status='live' produces the correct body."""
    result = LivenessResponse(status="live")
    assert result.status == "live"


def test_readiness_response_from_ok_status():
    """readiness_response_from produces ready=True for 'ok' status."""
    status = make_system_status(status="ok")
    result = readiness_response_from(status)
    assert isinstance(result, ReadinessResponse)
    assert result.ready is True
    assert result.status == "ok"


def test_readiness_response_from_degraded_status():
    """readiness_response_from produces ready=False for 'degraded' status."""
    status = make_system_status(status="degraded", websocket_connected=False)
    result = readiness_response_from(status)
    assert result.ready is False
    assert result.status == "degraded"


def test_readiness_response_from_starting_status():
    """readiness_response_from produces ready=False for 'starting' status."""
    status = make_system_status(status="starting", websocket_connected=False)
    result = readiness_response_from(status)
    assert result.ready is False
    assert result.status == "starting"
