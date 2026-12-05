"""Manually-discovered domains get their const.py enums like any other domain.

A manual override replaces entity-class property discovery only. The enum extractors read the component's
``const.py``, not the entity module, so a manual domain's ``StrEnum`` and ``IntFlag`` classes still generate.
"""

from pathlib import Path

from hassette_codegen.ha_source import DiscoveredDomain
from hassette_codegen.overrides import DomainOverride
from hassette_codegen.pipeline import _extract_domain

CONST_PY = """from enum import IntFlag, StrEnum


class GadgetStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"


class GadgetEntityFeature(IntFlag):
    PAUSE = 1
    RESUME = 2
"""


def test_manual_domain_extracts_const_enums(tmp_path: Path) -> None:
    component = tmp_path / "homeassistant" / "components" / "gadget"
    component.mkdir(parents=True)
    (component / "const.py").write_text(CONST_PY, encoding="utf-8")
    domain = DiscoveredDomain(
        name="gadget", path=component, has_services_yaml=False, has_const_py=True, entity_module=None
    )
    overrides = {"gadget": DomainOverride(domain="gadget", discovery="manual", state_base_class="NumericBaseState")}

    extracted = _extract_domain(tmp_path, domain, overrides)

    assert [(e.name, list(e.members)) for e in extracted.strenums] == [
        ("GadgetStatus", [("ACTIVE", "active"), ("PAUSED", "paused")])
    ]
    assert [(e.name, list(e.members)) for e in extracted.features] == [
        ("GadgetEntityFeature", [("PAUSE", 1), ("RESUME", 2)])
    ]
    assert extracted.base_class == "NumericBaseState"
