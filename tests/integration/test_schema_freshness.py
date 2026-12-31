"""Tests that schema files match current backend models.

These tests regenerate ws-schema.json, openapi.json, hassette.schema.json, and
hassette-parts.generated.ts in memory and assert they match the files on disk. If a test fails, run
``python scripts/export_schemas.py`` to update the schema files.
"""

import json
from pathlib import Path

import pytest
from schema_helpers import (
    build_config_schema,
    build_openapi_schema,
    build_parts_module,
    build_ws_schema,
    create_stub_hassette,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
FRONTEND_DIR = REPO_ROOT / "frontend"


class TestSchemaFreshness:
    """Verify that committed schema files match what the backend generates."""

    def test_ws_schema_matches_models(self) -> None:
        generated = build_ws_schema()

        schema_path = FRONTEND_DIR / "ws-schema.json"
        assert schema_path.exists(), f"{schema_path} not found — run: python scripts/export_schemas.py"

        on_disk = json.loads(schema_path.read_text())
        assert generated == on_disk, "frontend/ws-schema.json is stale — run: python scripts/export_schemas.py"

    def test_config_schema_matches_model(self) -> None:
        generated = build_config_schema()

        schema_path = REPO_ROOT / "hassette.schema.json"
        assert schema_path.exists(), f"{schema_path} not found — run: python scripts/export_schemas.py"

        on_disk = json.loads(schema_path.read_text())
        assert generated == on_disk, "hassette.schema.json is stale — run: python scripts/export_schemas.py"

    def test_openapi_schema_matches_app(self) -> None:
        stub = create_stub_hassette()
        generated = build_openapi_schema(stub)

        openapi_path = FRONTEND_DIR / "openapi.json"
        assert openapi_path.exists(), f"{openapi_path} not found — run: python scripts/export_schemas.py"

        on_disk = json.loads(openapi_path.read_text())
        assert generated == on_disk, "frontend/openapi.json is stale — run: python scripts/export_schemas.py"

    def test_web_ui_parts_match_the_backend_list(self) -> None:
        parts_path = FRONTEND_DIR / "src" / "utils" / "hassette-parts.generated.ts"
        assert parts_path.read_text() == build_parts_module(), (
            f"{parts_path.name} is stale — run: python scripts/export_schemas.py"
        )

    @pytest.mark.parametrize(
        "msg_type",
        [
            "AppStatusChangedWsMessage",
            "LogHintWsMessage",
            "ConnectedWsMessage",
            "ConnectivityWsMessage",
            "ServiceStatusWsMessage",
            "ExecutionCompletedWsMessage",
        ],
    )
    def test_all_ws_message_types_have_timestamp(self, msg_type: str) -> None:
        """Every WS message type must include 'timestamp' in its required fields."""
        schema = build_ws_schema()

        msg_schema = schema["$defs"][msg_type]
        assert "timestamp" in msg_schema.get("required", []), f"{msg_type} is missing 'timestamp' in required fields"

    def test_execution_completed_has_kind_field(self) -> None:
        """ExecutionCompletedData must include 'kind' in its required fields."""
        schema = build_ws_schema()

        data_schema = schema["$defs"]["ExecutionCompletedData"]
        assert "kind" in data_schema.get("required", []), "ExecutionCompletedData is missing required 'kind' field"
