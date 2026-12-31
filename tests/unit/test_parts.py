"""Hassette's list of its own parts is complete."""

from pathlib import Path

from hassette_wire import HassettePart

from hassette.config.config import HassetteConfig
from hassette.core.core import Hassette
from hassette.parts import PARTS, SERVICE_IF_BROKEN, SERVICE_PARTS
from tests.support.harness import preserve_config

_DIAGNOSTICS_DOC = Path(__file__).parents[2] / "docs" / "pages" / "web-ui" / "diagnostics.md"


def test_every_part_is_listed() -> None:
    assert set(PARTS) == set(HassettePart)


def test_every_framework_service_belongs_to_a_part(test_config: HassetteConfig) -> None:
    with preserve_config(test_config):
        services = {child.class_name for child in Hassette(test_config).children}

    # Equality, so a new service without a part fails and so does an entry for a service that's gone.
    assert services == set(SERVICE_PARTS)


def test_services_with_their_own_consequence_exist() -> None:
    assert set(SERVICE_IF_BROKEN) <= set(SERVICE_PARTS)


def test_the_docs_describe_each_part_as_the_page_does() -> None:
    table = _DIAGNOSTICS_DOC.read_text().split("|------|--------------|\n")[1].split("\n\n")[0]
    assert table.splitlines() == [
        f"| {name} | {part.services.does.removesuffix('.')} |" for name, part in PARTS.items() if part.services
    ]
