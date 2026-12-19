"""Tests for ``make_mock_hassette``: a sealed mock still records the service calls production code makes."""

from tests.support.mock_hassette import make_mock_hassette


def test_sealed_mock_records_lifecycle_row_and_broadcast_calls() -> None:
    hassette = make_mock_hassette()

    build = object()
    hassette.session_manager.write_lifecycle_row(build)
    hassette.runtime_query_service.publish_app_status("change")
    hassette.runtime_query_service.publish_entity_state("entity")
    hassette.runtime_query_service.put_to_clients({"type": "x"})

    hassette.session_manager.write_lifecycle_row.assert_called_once_with(build)
    hassette.runtime_query_service.publish_app_status.assert_called_once_with("change")
    hassette.runtime_query_service.publish_entity_state.assert_called_once_with("entity")
    hassette.runtime_query_service.put_to_clients.assert_called_once_with({"type": "x"})
