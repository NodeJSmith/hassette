"""Every one of Hassette's own services belongs to a part the Diagnostics page shows."""

from hassette_wire import HassettePart

from hassette.config.config import HassetteConfig
from hassette.config.setting_ui import SettingGroup
from hassette.core.core import Hassette
from hassette.core.service_parts import SERVICE_PARTS
from tests.support.harness import preserve_config


def test_every_framework_service_belongs_to_a_part(test_config: HassetteConfig) -> None:
    with preserve_config(test_config):
        services = {child.class_name for child in Hassette(test_config).children}

    # Equality, so a new service without a part fails and so does an entry for a service that's gone.
    assert services == set(SERVICE_PARTS)


def test_parts_are_named_as_the_setting_groups_are() -> None:
    """Config groups its settings by these names, and the web UI orders both pages by one list of them."""
    assert set(HassettePart) - {HassettePart.INTEGRATION} <= {group.value for group in SettingGroup}
