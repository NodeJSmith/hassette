"""Fixtures and helpers for tests that boot ``IntegrationService`` against a real ``hassette-state.db``.

Imported directly by ``test_integration_service.py`` and ``test_entity_store.py`` rather than re-exported from
``conftest.py``, so the ``db`` fixture's name stays local to the files that use it.
"""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from hassette.core.integration_service import IntegrationService
from hassette.core.integration_store import STATE_DB_FILENAME
from hassette.integration import Integration
from tests.support.factories import make_bare_app
from tests.support.sql import sqlite_conn


def owner(instance_name: str = "kitchen") -> Any:
    """A stand-in for an instance's ``Integration``: the service reads only its identity."""
    return SimpleNamespace(
        app_key="my_app", instance_name=instance_name, instance_key=("my_app", instance_name), _closed=False
    )


@dataclass
class StateDb:
    """The mock hassette whose ``data_dir`` holds ``hassette-state.db``, and every service booted against it."""

    hassette: MagicMock
    services: list[IntegrationService] = field(default_factory=list)

    @property
    def path(self) -> Path:
        return self.hassette.config.data_dir / STATE_DB_FILENAME


@pytest.fixture
async def db(db_hassette: MagicMock) -> AsyncIterator[StateDb]:
    state = StateDb(db_hassette)
    try:
        yield state
    finally:
        for service in state.services:
            await service.close_store()


async def start_service(db: StateDb) -> IntegrationService:
    """Build and initialize a service, as one hassette boot does."""
    service = IntegrationService(db.hassette, parent=None)
    db.services.append(service)
    await service.on_initialize()
    return service


def stored_documents(db: StateDb) -> dict[tuple[str, str], Any]:
    """Every stored document, parsed, keyed by ``(app_key, instance_name)``."""
    with sqlite_conn(db.path) as conn:
        rows = conn.execute("SELECT app_key, instance_name, doc FROM entities").fetchall()
    return {(app_key, instance_name): json.loads(doc) for app_key, instance_name, doc in rows}


def write_document(db: StateDb, instance_name: str, doc: str) -> None:
    """Overwrite ``my_app/<instance_name>``'s stored document with raw text, as outside editing would."""
    with sqlite_conn(db.path) as conn:
        conn.execute(
            "INSERT INTO entities VALUES ('my_app', ?, ?) ON CONFLICT DO UPDATE SET doc = excluded.doc",
            (instance_name, doc),
        )
        conn.commit()


def stored_rows(db: StateDb) -> list[tuple[Any, ...]]:
    """Every stored entity as ``(instance_name, key, platform, value, attributes as JSON text)``."""
    rows = [
        (
            instance_name,
            record["key"],
            record["platform"],
            record["value"],
            None if record["attributes"] is None else json.dumps(record["attributes"]),
        )
        for (_, instance_name), doc in stored_documents(db).items()
        for record in doc["entities"]
    ]
    return sorted(rows, key=lambda row: (row[0], row[1]))


def make_integration(service: IntegrationService) -> Integration:
    """A real ``Integration`` for instance ``my_app/kitchen``, on a bare app whose hassette points at ``service``."""
    app = make_bare_app(app_key="my_app", instance_name="kitchen")
    cast("Any", app.hassette).integration_service = service
    return app.integration
