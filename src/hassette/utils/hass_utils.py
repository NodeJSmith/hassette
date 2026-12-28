"""Utility functions for Home Assistant.

These have been copied from HA to ensure we use the same logic.
"""

import functools
import re
from typing import Any

MAX_EXPECTED_ENTITY_IDS = 16384
_OBJECT_ID = r"(?!_)[\da-z_]+(?<!_)"
_DOMAIN = r"(?!.+__)" + _OBJECT_ID
VALID_DOMAIN = re.compile(r"^" + _DOMAIN + r"$")
VALID_ENTITY_ID = re.compile(r"^" + _DOMAIN + r"\." + _OBJECT_ID + r"$")


@functools.lru_cache(MAX_EXPECTED_ENTITY_IDS)
def split_entity_id(entity_id: str) -> tuple[str, str]:
    """Split a state entity ID into domain and object ID."""
    domain, _, object_id = entity_id.partition(".")
    if not domain or not object_id:
        raise ValueError(f"Invalid entity ID {entity_id}")
    return domain, object_id


@functools.lru_cache(512)
def valid_entity_id(entity_id: str | None) -> bool:
    """Test if an entity ID is a valid format.

    Format: <domain>.<entity> where both are slugs.
    """
    if entity_id is None:
        return False
    return VALID_ENTITY_ID.match(entity_id) is not None


@functools.lru_cache(512)
def extract_domain(entity_id: str) -> str:
    """Extract the domain from an entity ID."""
    domain, _ = split_entity_id(entity_id)
    return domain


def make_entity_id(entity_id: str, domain: str) -> str:
    """Ensure the entity_id has the correct domain prefix.

    If the entity_id already contains a domain prefix, validate that it matches the expected domain.

    Args:
        entity_id: The entity ID, with or without domain prefix.
        domain: The expected domain prefix (e.g., "light").

    Returns:
        The entity ID with the correct domain prefix.

    Raises:
        ValueError: If the entity_id has a domain prefix that does not match the expected domain.
    """
    if "." in entity_id:
        entity_domain, _ = split_entity_id(entity_id)
        if entity_domain != domain:
            raise ValueError(f"Entity ID '{entity_id}' has domain '{entity_domain}', expected '{domain}'.")
        if not valid_entity_id(entity_id):
            raise ValueError(f"Entity ID '{entity_id}' is not valid.")
        return entity_id

    output_entity_id = f"{domain}.{entity_id}"
    if not valid_entity_id(output_entity_id):
        raise ValueError(f"Generated entity ID '{output_entity_id}' is not valid.")
    return output_entity_id


def context_id_of(state_or_result: Any) -> str | None:
    """The ``context.id`` Home Assistant puts on a state object or a service/event result, else None.

    Shared by the WebSocket reply and the REST ``set_state`` response, which both carry it this way.
    """
    context = state_or_result.get("context") if isinstance(state_or_result, dict) else None
    context_id = context.get("id") if isinstance(context, dict) else None
    return context_id if isinstance(context_id, str) else None


def parse_entity_ids(value: Any) -> list[str]:
    """Return the IDs in a service call's ``entity_id`` value, split and lowercased as Home Assistant's validator does.

    Home Assistant accepts a string, a list, or a comma-separated string.
    """
    items = value if isinstance(value, list | tuple) else [value]
    return [part.strip().lower() for item in items for part in str(item).split(",") if part.strip()]
