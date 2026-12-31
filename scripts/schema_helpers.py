"""Shared generation logic for schema export and freshness checking.

``scripts/export_schemas.py`` writes the OpenAPI, WebSocket, and config JSON
Schemas, and the web UI's copy of ``hassette.parts``, to disk.
``tools/check_schemas_fresh.py`` regenerates the same files in memory and diffs
them against the committed ones. Both need the exact same stub Hassette instance
and generation logic — this module is the single source of truth so the two
callers can't drift apart.
"""

import json
from unittest.mock import MagicMock

from hassette_wire import WsServerMessage
from pydantic import TypeAdapter

from hassette.config.config import HassetteConfig
from hassette.parts import PARTS, SERVICE_IF_BROKEN
from hassette.pipeline_counters import FREEZES
from hassette.web.app import create_fastapi_app

CONFIG_SCHEMA_URL = "https://json-schema.org/draft/2020-12/schema"
CONFIG_SCHEMA_TITLE = "Hassette Configuration"
CONFIG_SCHEMA_DESCRIPTION = "Configuration schema for hassette.toml — the Hassette automation framework config file."


def create_stub_hassette() -> MagicMock:
    """Build a MagicMock that satisfies ``create_fastapi_app`` without a live Home Assistant connection."""
    stub = MagicMock()
    stub.config.web_api.cors_origins = ()
    stub.config.web_api.run_ui = False  # no SPA serving needed for schema export
    return stub


def build_config_schema() -> dict:
    """Build the hassette.toml JSON Schema, wrapping HassetteConfig under a ``hassette`` key."""
    raw = HassetteConfig.model_json_schema()
    defs = raw.pop("$defs", {})
    raw.pop("title", None)
    return {
        "$schema": CONFIG_SCHEMA_URL,
        "title": CONFIG_SCHEMA_TITLE,
        "description": CONFIG_SCHEMA_DESCRIPTION,
        "type": "object",
        "properties": {"hassette": raw},
        "$defs": defs,
    }


def build_openapi_schema(stub: MagicMock) -> dict:
    """Create the FastAPI app from ``stub`` and return its OpenAPI schema."""
    app = create_fastapi_app(stub)
    return app.openapi()


def build_ws_schema() -> dict:
    """Return the WsServerMessage Pydantic JSON Schema."""
    adapter = TypeAdapter(WsServerMessage)
    return adapter.json_schema()


def build_parts_module() -> str:
    """Return the TypeScript module holding the web UI's copy of ``hassette.parts``."""
    parts = [
        {
            "name": name.value,
            "services": {"does": part.services.does, "ifBroken": part.services.if_broken} if part.services else None,
            "settings": part.settings,
            "countsNote": part.counts_note,
        }
        for name, part in PARTS.items()
    ]
    freezes = {"part": FREEZES.part.value, "name": FREEZES.name, "meaning": FREEZES.meaning}
    constants = {"PARTS": parts, "SERVICE_IF_BROKEN": dict(SERVICE_IF_BROKEN), "FREEZES": freezes}
    header = "// Generated from src/hassette/parts.py by scripts/export_schemas.py. Do not edit.\n"
    return header + "".join(
        f"\nexport const {name} = {json.dumps(value, indent=2, ensure_ascii=False)} as const;\n"
        for name, value in constants.items()
    )
