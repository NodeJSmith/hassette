"""Hassette's list of its own parts is complete."""

from hassette_wire import HassettePart

from hassette.config.config import HassetteConfig
from hassette.core.core import Hassette
from hassette.parts import PARTS, SERVICE_IF_BROKEN, SERVICE_PARTS
from tests.support.harness import preserve_config


def test_every_part_is_listed() -> None:
    assert set(PARTS) == set(HassettePart)


def test_every_framework_service_belongs_to_a_part(test_config: HassetteConfig) -> None:
    with preserve_config(test_config):
        services = {child.class_name for child in Hassette(test_config).children}

    # Equality, so a new service without a part fails and so does an entry for a service that's gone.
    assert services == set(SERVICE_PARTS)


def test_services_with_their_own_consequence_exist() -> None:
    assert set(SERVICE_IF_BROKEN) <= set(SERVICE_PARTS)
