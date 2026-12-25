"""The helper definitions ``FakeApi`` holds in place of Home Assistant's helper storage."""

import copy
from collections.abc import Collection
from logging import getLogger
from typing import Any

from pydantic import BaseModel, ValidationError
from slugify import slugify

from hassette.api.helpers import DOMAIN_DISPATCH
from hassette.exceptions import CommandRejectedError

LOGGER = getLogger(__name__)

RECORD_TYPE_TO_DOMAIN: dict[type[BaseModel], str] = {record: domain for domain, record in DOMAIN_DISPATCH.items()}
"""Helper domain of each record class ``seed()`` accepts."""


class HelperStore:
    """Stored helper definitions by domain and id, as raw items like Home Assistant's.

    Answers the four storage commands (``<domain>/list``, ``create``, ``update``, ``delete``) the way Home Assistant
    does: it generates ids and fills in defaults. It rejects only an item the record model rejects: Home Assistant's
    checks on ranges, options and empty names don't run. Items are copied in and out, so nothing a caller holds is
    shared with the store. It records nothing; ``FakeApi`` does that.
    """

    def __init__(self) -> None:
        self._items: dict[str, dict[str, dict[str, Any]]] = {domain: {} for domain in DOMAIN_DISPATCH}

    def seed(self, record: BaseModel) -> None:
        """Store ``record`` as an existing helper.

        Raises:
            ValueError: If it isn't a helper record, or its id is already stored.
        """
        domain = RECORD_TYPE_TO_DOMAIN.get(type(record))
        if domain is None:
            raise ValueError(
                f"Unknown helper record type: {type(record).__name__}. "
                f"Expected one of: {sorted(t.__name__ for t in RECORD_TYPE_TO_DOMAIN)}"
            )
        item = record.model_dump()
        if item["id"] in self._items[domain]:
            raise ValueError(
                f"A {type(record).__name__} with id={item['id']!r} is already stored. "
                "Use another id, or change the stored one with await harness.api.helpers.update(...). "
                "If the app creates this one at startup only when it's missing, seed it before the app starts: "
                "AppTestHarness(..., start_app=False), harness.seed_helper(...), then await harness.start_app()."
            )
        self._items[domain][item["id"]] = item

    def items(self, domain: str) -> list[dict[str, Any]]:
        """Return every stored item of ``domain``."""
        return copy.deepcopy(list(self._items[domain].values()))

    def create(self, domain: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Store a new item under an id generated from its name, and return it."""
        helper_id = generate_helper_id(self._items[domain].keys(), fields.get("name") or "")
        return self._store(domain, helper_id, fields)

    def update(self, domain: str, helper_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Replace a stored item with ``fields``, as Home Assistant does, and return it."""
        self._require(domain, helper_id)
        return self._store(domain, helper_id, fields)

    def delete(self, domain: str, helper_id: str) -> None:
        """Remove a stored item."""
        self._require(domain, helper_id)
        del self._items[domain][helper_id]

    def _require(self, domain: str, helper_id: str) -> None:
        if helper_id not in self._items[domain]:
            raise CommandRejectedError(
                f"{domain} helper {helper_id!r} not found. Seed it with harness.seed_helper() first.", code="not_found"
            )

    def _store(self, domain: str, helper_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Validate and store an item, raising ``CommandRejectedError(code="invalid_format")`` if it is invalid."""
        try:
            # Validating fills in the defaults Home Assistant's own schema would.
            item = DOMAIN_DISPATCH[domain].model_validate({**fields, "id": helper_id}).model_dump()
        except ValidationError as exc:
            raise CommandRejectedError(f"{domain} helper is invalid: {exc}", code="invalid_format") from exc
        self._items[domain][helper_id] = item
        return copy.deepcopy(item)


def slugify_helper_name(name: str) -> str:
    """Return the id Home Assistant derives from a helper's name (``homeassistant.util.slugify``)."""
    if not name:
        return ""
    return slugify(name, separator="_") or "unknown"


def generate_helper_id(existing_ids: Collection[str], name: str) -> str:
    """Return the id Home Assistant would give a new helper: its slug, with ``_2``, ``_3``, ... if that is taken."""
    base_id = slugify_helper_name(name)
    helper_id = base_id
    suffix = 2
    while helper_id in existing_ids:
        helper_id = f"{base_id}_{suffix}"
        suffix += 1
    if helper_id != base_id:
        LOGGER.debug("Helper name %r got id %r because %r was already taken", name, helper_id, base_id)
    return helper_id
