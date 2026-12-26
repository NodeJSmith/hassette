"""Characterization tests for tools/check_module_boundaries.py.

The layer map (#3231): an import from the same or a higher layer is flagged in every import form,
type-only imports are exempt, every package must be placed, and a nested map orders one package's
children. Import cycles between files are flagged with the chain that closes them.

Named rules: ``bus-no-ha-events`` (#1136), ``testing-isolation`` (#1333) and ``no-hassette-client``
(#2387, #3302), plus the ``applies_*`` predicates that scope a ``Rule`` to a nested package (#2381).

The private-attr reach-through rule (#1091): ``hassette._foo`` / ``self.hassette._foo`` is flagged
outside ``core/`` and ``testing/``, own-private ``self._foo`` and non-private/dunder access are not,
and ``PRIVATE_ATTR_ALLOWLIST`` entries are suppressed by (path, attr).

The ``model-copy-update`` rule (#2385): ``.model_copy(update=...)`` is flagged within
``MODEL_COPY_UPDATE_SCAN_PATHS`` and not outside it.
"""

import textwrap
from pathlib import Path

import check_module_boundaries
import pytest
from check_module_boundaries import (
    LAYER_MSG_TEMPLATE,
    LAYERS,
    MODEL_COPY_UPDATE_REASON,
    PRIVATE_ATTR_MSG_TEMPLATE,
    SRC,
    UNPLACED_MSG_TEMPLATE,
    Rule,
    applies_outside,
    applies_prefix,
    check_source,
    cycle_violation,
    in_model_copy_scope,
    is_exempt_subpackage,
    iter_paths,
    main,
    subpackage_of,
)

#: A stand-in allowlist entry; the real ``PRIVATE_ATTR_ALLOWLIST`` may be empty.
ALLOWLIST_FIXTURE: frozenset[tuple[str, str]] = frozenset({("resources/base.py", "_internal_hook")})

#: Any placed file in ``core/``; an invented name would be flagged as unplaced.
ANY_CORE_FILE = "core/core.py"

NO_HASSETTE_CLIENT_REASON = (
    "only hassette.cli may import hassette_client; the framework and server never depend on the client (#3302)"
)


def layer_msg(module: str, target: str, relation: str, importer: str) -> str:
    return LAYER_MSG_TEMPLATE.format(module=module, target=target, relation=relation, importer=importer)


@pytest.fixture
def fake_src(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the checker at an empty ``hassette`` package whose map is ``low`` below ``high``."""
    src = tmp_path / "hassette"
    src.mkdir()
    monkeypatch.setattr(check_module_boundaries, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(check_module_boundaries, "SRC", src)
    monkeypatch.setattr(check_module_boundaries, "LAYERS", {"hassette": (("low",), ("high",), ("__init__",))})
    return src


def write_files(src: Path, files: dict[str, str]) -> None:
    for rel_path, source in files.items():
        path = src / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)


def reach_through_msg(attr: str) -> str:
    return PRIVATE_ATTR_MSG_TEMPLATE.format(attr=attr)


@pytest.mark.parametrize("container", LAYERS)
def test_layers_place_each_child_once(container: str) -> None:
    root = SRC.parent / container.replace(".", "/")
    placed = [child for layer in LAYERS[container] for child in layer]
    on_disk = {
        path.relative_to(root).parts[0].removesuffix(".py") for path in iter_paths() if path.is_relative_to(root)
    }
    assert sorted(placed) == sorted(on_disk)


def test_lower_layer_import_not_flagged() -> None:
    assert check_source("from hassette.bus import Bus\n", "app/x.py") == []


def test_same_layer_import_flagged() -> None:
    src = "from hassette.scheduler import Scheduler\n"
    assert check_source(src, "api/x.py") == [
        (1, layer_msg("hassette.scheduler", "scheduler", "on the same layer as", "api"))
    ]


def test_import_within_a_package_not_flagged() -> None:
    src = "from hassette.testing.helpers import wire_up\n"
    assert check_source(src, "testing/x.py") == []
    assert check_source("from hassette.core.database.sql import x\n", "core/database/telemetry/x.py") == []


def test_nested_file_takes_its_package_layer() -> None:
    src = "from hassette.core import Hassette\n"
    assert check_source(src, "bus/predicates/x.py") == [(1, layer_msg("hassette.core", "core", "above", "bus"))]


def test_import_inside_a_function_flagged() -> None:
    src = "def f():\n    from hassette.core import Hassette\n"
    assert check_source(src, "bus/x.py") == [(2, layer_msg("hassette.core", "core", "above", "bus"))]


def test_name_from_the_root_package_is_an_import_of_the_root() -> None:
    # ``App`` is a name in hassette/__init__.py, not a module, so this depends on the root package.
    src = "from hassette import App, context\n"
    assert check_source(src, "bus/x.py") == [(1, layer_msg("hassette", "__init__", "above", "bus"))]
    assert check_source(src, "server.py") == []


def test_root_module_is_layered() -> None:
    src = "from hassette.utils import x\n"
    assert check_source(src, "context.py") == [(1, layer_msg("hassette.utils", "utils", "above", "context"))]
    assert check_source(src, "logging_.py") == []


@pytest.mark.parametrize("rel_path", ["newpkg/x.py", "newpkg/__init__.py"])
def test_unplaced_package_flagged(rel_path: str) -> None:
    expected = UNPLACED_MSG_TEMPLATE.format(child="newpkg", container="hassette")
    assert check_source("", rel_path) == [(1, expected)]


def test_unplaced_root_module_flagged() -> None:
    expected = UNPLACED_MSG_TEMPLATE.format(child="newmod", container="hassette")
    assert check_source("", "newmod.py") == [(1, expected)]


def test_core_packages_are_ordered() -> None:
    upward = "from hassette.core.websocket.io import x\n"
    assert check_source(upward, "core/database/x.py") == [
        (1, layer_msg("hassette.core.websocket.io", "websocket", "above", "database"))
    ]
    assert check_source(upward, "core/app_lifecycle/x.py") == []
    # The order inside core doesn't apply to an importer outside it.
    assert check_source(upward, "server.py") == []


def test_unplaced_core_file_flagged() -> None:
    expected = UNPLACED_MSG_TEMPLATE.format(child="newmod", container="hassette.core")
    assert check_source("", "core/newmod.py") == [(1, expected)]


def test_cycle_between_files_of_one_package_flagged(fake_src: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_files(
        fake_src,
        {
            "__init__.py": "",
            "low/__init__.py": "",
            "low/a.py": "import os\nfrom hassette.low.b import x\n",
            "low/b.py": "def f():\n    from . import c\n",
            "low/c.py": "import hassette.low.a\n",
        },
    )
    violation = cycle_violation(iter_paths())
    assert violation is not None
    importer, lineno, message = violation
    chain = message.removeprefix("import-cycle: ").split(" -> ")
    assert chain[0] == chain[-1] == importer
    # The cycle can be entered at any file, but must follow the import direction a -> b -> c -> a.
    next_of = {
        "hassette.low.a": "hassette.low.b",
        "hassette.low.b": "hassette.low.c",
        "hassette.low.c": "hassette.low.a",
    }
    assert [next_of[module] for module in chain[:-1]] == chain[1:]
    assert len(chain) == 4
    assert lineno == {"hassette.low.a": 2, "hassette.low.b": 2, "hassette.low.c": 1}[importer]

    assert main() == 1
    assert message in capsys.readouterr().out


def test_type_only_import_does_not_close_a_cycle(fake_src: Path) -> None:
    write_files(
        fake_src,
        {
            "__init__.py": "",
            "low/__init__.py": "",
            "low/a.py": "from hassette.low.b import x\n",
            "low/b.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from hassette.low.a import y\n",
        },
    )
    assert main() == 0


def test_package_init_reexporting_its_modules_is_not_a_cycle(fake_src: Path) -> None:
    # b runs low/__init__.py by importing a sibling module, but doesn't depend on a name from it.
    write_files(
        fake_src,
        {
            "__init__.py": "",
            "low/__init__.py": "from .b import x\n",
            "low/a.py": "",
            "low/b.py": "from . import a\nfrom hassette.low import a\n",
        },
    )
    assert main() == 0


def test_name_from_own_package_init_closes_a_cycle(fake_src: Path) -> None:
    write_files(
        fake_src,
        {"__init__.py": "", "low/__init__.py": "from .b import x\n", "low/b.py": "from hassette.low import NAME\n"},
    )
    assert cycle_violation(iter_paths()) is not None


def test_production_import_of_testing_flagged() -> None:
    src = "from hassette.testing import build_fake_ws\n"
    assert check_source(src, ANY_CORE_FILE) == [
        (
            1,
            layer_msg("hassette.testing", "testing", "above", "core"),
        )
    ]


def test_submodule_import_flagged() -> None:
    src = "import hassette.testing.ws_mocks\n"
    assert check_source(src, "bus/x.py") == [
        (
            1,
            layer_msg("hassette.testing.ws_mocks", "testing", "above", "bus"),
        )
    ]


def test_bare_hassette_import_of_testing_flagged() -> None:
    # ``testing`` is a module, so it is the import target, not the root package.
    src = "from hassette import testing\n"
    assert check_source(src, ANY_CORE_FILE) == [
        (
            1,
            layer_msg("hassette.testing", "testing", "above", "core"),
        )
    ]


def test_type_checking_import_exempt() -> None:
    src = textwrap.dedent(
        """\
        from typing import TYPE_CHECKING

        if TYPE_CHECKING:
            from hassette.testing import FakeApi
        """
    )
    assert check_source(src, ANY_CORE_FILE) == []


def test_runtime_import_in_type_checking_else_not_exempt() -> None:
    # Only the ``if TYPE_CHECKING`` body is exempt; the ``else`` runs at runtime.
    src = textwrap.dedent(
        """\
        from typing import TYPE_CHECKING

        if TYPE_CHECKING:
            pass
        else:
            from hassette.testing import build_fake_ws
        """
    )
    assert check_source(src, ANY_CORE_FILE) == [
        (
            6,
            layer_msg("hassette.testing", "testing", "above", "core"),
        )
    ]


def test_relative_import_of_testing_module_flagged() -> None:
    # ``from ..testing import x`` inside hassette.core resolves to hassette.testing.
    src = "from ..testing import build_fake_ws\n"
    assert check_source(src, ANY_CORE_FILE) == [
        (
            1,
            layer_msg("hassette.testing", "testing", "above", "core"),
        )
    ]


def test_relative_bare_import_of_testing_flagged() -> None:
    # ``from .. import testing`` inside hassette.core: the alias is the submodule.
    src = "from .. import testing\n"
    assert check_source(src, ANY_CORE_FILE) == [
        (
            1,
            layer_msg("hassette.testing", "testing", "above", "core"),
        )
    ]


def test_relative_import_to_sibling_testing_not_flagged() -> None:
    # ``from .testing import x`` resolves to hassette.core.testing, a different
    # package than the real hassette.testing — no false positive.
    src = "from .testing import x\n"
    assert check_source(src, ANY_CORE_FILE) == []


def test_relative_import_above_root_not_flagged() -> None:
    # ``from ..testing import x`` from a single-component package climbs above the
    # root — invalid Python, so it resolves to nothing rather than a bogus match.
    src = "from ..testing import build_fake_ws\n"
    assert check_source(src, "server.py") == []


def test_non_hassette_import_ignored() -> None:
    assert check_source("import os\nfrom collections import abc\n", ANY_CORE_FILE) == []


def test_bare_hassette_private_access_flagged() -> None:
    src = "x = hassette._scheduler_service\n"
    assert check_source(src, "scheduler/x.py") == [(1, reach_through_msg("_scheduler_service"))]


def test_self_hassette_private_access_flagged() -> None:
    # The common shape: a resource reaching through its `self.hassette` reference.
    src = "x = self.hassette._bus_service\n"
    assert check_source(src, "bus/x.py") == [(1, reach_through_msg("_bus_service"))]


def test_own_private_access_not_flagged() -> None:
    # `self._foo` is ordinary intra-object privacy, not a reach-through into the core object.
    assert check_source("x = self._bus_service\n", "bus/x.py") == []


def test_non_private_hassette_attr_not_flagged() -> None:
    assert check_source("x = self.hassette.config\n", "bus/x.py") == []


def test_dunder_hassette_attr_not_flagged() -> None:
    # Dunder/mangled access is not the single-underscore reach-through the rule targets.
    assert check_source("x = hassette.__class__\n", "bus/x.py") == []


def test_private_access_in_core_exempt() -> None:
    # core owns Hassette; reading its private slots there is not a reach-through.
    assert check_source("x = self.hassette._state_proxy\n", ANY_CORE_FILE) == []


def test_allowlisted_path_attr_suppressed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_module_boundaries, "PRIVATE_ATTR_ALLOWLIST", ALLOWLIST_FIXTURE)
    src = "x = self.hassette._internal_hook()\n"
    assert check_source(src, "resources/base.py") == []


def test_allowlist_scoped_to_path(monkeypatch: pytest.MonkeyPatch) -> None:
    # The same attr in a different file is still flagged — the allowlist is (path, attr)-scoped.
    monkeypatch.setattr(check_module_boundaries, "PRIVATE_ATTR_ALLOWLIST", ALLOWLIST_FIXTURE)
    src = "x = self.hassette._internal_hook()\n"
    assert check_source(src, "resources/other.py") == [(1, reach_through_msg("_internal_hook"))]


def test_chained_private_access_flagged_once() -> None:
    # `hassette._state_proxy.states` — only the private hop is flagged, not the trailing `.states`.
    src = "x = self.hassette._state_proxy.states\n"
    assert check_source(src, "state_manager/x.py") == [(1, reach_through_msg("_state_proxy"))]


def test_bus_import_of_ha_events_flagged() -> None:
    src = "from hassette.events.hass.hass import RawStateChangeEvent\n"
    assert check_source(src, "bus/x.py") == [
        (
            1,
            "bus-no-ha-events: imports hassette.events.hass.hass — "
            "bus is a generic pub/sub kernel; HA event types are injected from core (#1136)",
        )
    ]


def test_bus_import_of_ha_events_submodule_flagged() -> None:
    src = "from hassette.events.hass.raw import HassStateDict\n"
    assert check_source(src, "bus/x.py") == [
        (
            1,
            "bus-no-ha-events: imports hassette.events.hass.raw — "
            "bus is a generic pub/sub kernel; HA event types are injected from core (#1136)",
        )
    ]


def test_bus_type_checking_ha_events_import_exempt() -> None:
    src = textwrap.dedent(
        """\
        from typing import TYPE_CHECKING

        if TYPE_CHECKING:
            from hassette.events.hass.raw import HassStateDict
        """
    )
    assert check_source(src, "bus/x.py") == []


def test_bus_import_of_base_events_not_flagged() -> None:
    """Bus may import generic event types from hassette.events and hassette.events.base."""
    src = "from hassette.events.base import Event\n"
    assert check_source(src, "bus/x.py") == []


def test_bus_import_of_ha_events_subpackage_by_name_flagged() -> None:
    src = "from hassette.events import hass\n"
    assert check_source(src, "bus/x.py") == [
        (
            1,
            "bus-no-ha-events: imports hassette.events.hass — "
            "bus is a generic pub/sub kernel; HA event types are injected from core (#1136)",
        )
    ]


def test_testing_import_of_tests_support_flagged() -> None:
    src = "from tests.support.factories import make_scheduled_job\n"
    assert check_source(src, "testing/x.py") == [
        (
            1,
            "testing-isolation: imports tests.support.factories — "
            "hassette.testing must not import tests.support (one-way dependency, #1333)",
        )
    ]


def test_testing_bare_import_of_tests_support_flagged() -> None:
    src = "import tests.support.helpers\n"
    assert check_source(src, "testing/x.py") == [
        (
            1,
            "testing-isolation: imports tests.support.helpers — "
            "hassette.testing must not import tests.support (one-way dependency, #1333)",
        )
    ]


def test_testing_import_of_bare_tests_support_flagged() -> None:
    src = "from tests.support import factories\n"
    assert check_source(src, "testing/x.py") == [
        (
            1,
            "testing-isolation: imports tests.support — "
            "hassette.testing must not import tests.support (one-way dependency, #1333)",
        )
    ]


def test_testing_bare_parent_import_of_tests_support_flagged() -> None:
    # ``from tests import support`` — the bare-parent form, analogous to ``from hassette
    # import testing`` — must be caught even though ``node.module``
    # resolves to ``"tests"``, not ``"tests.support"``.
    src = "from tests import support\n"
    assert check_source(src, "testing/x.py") == [
        (
            1,
            "testing-isolation: imports tests.support — "
            "hassette.testing must not import tests.support (one-way dependency, #1333)",
        )
    ]


def test_testing_dynamic_import_module_literal_flagged() -> None:
    # importlib.import_module("tests.support...") bypasses every static import/from form —
    # runtime_imports()'s dynamic-import handling must still catch it (#1333 "no escape hatch").
    src = textwrap.dedent(
        """\
        import importlib

        def f():
            importlib.import_module("tests.support.mock_hassette")
        """
    )
    assert check_source(src, "testing/x.py") == [
        (
            4,
            "testing-isolation: imports tests.support.mock_hassette — "
            "hassette.testing must not import tests.support (one-way dependency, #1333)",
        )
    ]


def test_testing_dynamic_bare_import_literal_flagged() -> None:
    # Bare __import__("tests.support...") is the same escape hatch as importlib.import_module.
    src = textwrap.dedent(
        """\
        def f():
            __import__("tests.support.mock_hassette")
        """
    )
    assert check_source(src, "testing/x.py") == [
        (
            2,
            "testing-isolation: imports tests.support.mock_hassette — "
            "hassette.testing must not import tests.support (one-way dependency, #1333)",
        )
    ]


def test_testing_dynamic_import_bound_name_flagged() -> None:
    # `from importlib import import_module` then calling the bound name has an ast.Name
    # callee, not the ast.Attribute form `importlib.import_module(...)` matches — this is
    # the same escape hatch, just via a different import form (PR #1881 review finding).
    src = textwrap.dedent(
        """\
        from importlib import import_module

        def f():
            import_module("tests.support.mock_hassette")
        """
    )
    assert check_source(src, "testing/x.py") == [
        (
            4,
            "testing-isolation: imports tests.support.mock_hassette — "
            "hassette.testing must not import tests.support (one-way dependency, #1333)",
        )
    ]


def test_testing_dynamic_import_non_literal_arg_not_flagged() -> None:
    # A dynamic import whose target isn't a string literal can't be resolved statically —
    # not a false positive, just outside what an AST walker can verify.
    src = textwrap.dedent(
        """\
        import importlib

        def f(mod_name):
            importlib.import_module(mod_name)
        """
    )
    assert check_source(src, "testing/x.py") == []


def test_testing_isolation_type_checking_exempt() -> None:
    src = textwrap.dedent(
        """\
        from typing import TYPE_CHECKING

        if TYPE_CHECKING:
            from tests.support.factories import make_scheduled_job
        """
    )
    assert check_source(src, "testing/x.py") == []


def test_testing_import_of_private_module_not_flagged() -> None:
    # hassette.testing importing its own private submodules is fine.
    src = "from hassette.testing._factories import make_state_dict\n"
    assert check_source(src, "testing/x.py") == []


def test_testing_isolation_not_applied_outside_testing_layer() -> None:
    # tests.support imports are only forbidden inside hassette.testing itself.
    src = "from tests.support.factories import make_scheduled_job\n"
    assert check_source(src, ANY_CORE_FILE) == []


@pytest.mark.parametrize("rel_path", ["core/core.py", "web/x.py", "api/x.py", "server.py"])
def test_hassette_client_import_rejected_outside_cli(rel_path: str) -> None:
    # "hassette_client" is a bare WATCHED_ROOTS entry, so the imported name is reassembled onto the root.
    src = "from hassette_client import HassetteClient\n"
    expected_msg = f"no-hassette-client: imports hassette_client.HassetteClient — {NO_HASSETTE_CLIENT_REASON}"
    assert check_source(src, rel_path) == [(1, expected_msg)]


@pytest.mark.parametrize("rel_path", ["cli/x.py", "cli/commands/x.py"])
def test_hassette_client_import_allowed_in_cli(rel_path: str) -> None:
    src = "from hassette_client import HassetteClient\nimport hassette_client.plugin\n"
    assert check_source(src, rel_path) == []


def test_hassette_client_star_import_rejected_outside_cli() -> None:
    assert check_source("from hassette_client import *\n", ANY_CORE_FILE) == [
        (1, f"no-hassette-client: imports hassette_client — {NO_HASSETTE_CLIENT_REASON}")
    ]


def test_hassette_client_submodule_import_rejected_outside_cli() -> None:
    src = "import hassette_client.plugin\n"
    assert check_source(src, ANY_CORE_FILE) == [
        (1, f"no-hassette-client: imports hassette_client.plugin — {NO_HASSETTE_CLIENT_REASON}")
    ]


def test_subpackage_of_top_level_file() -> None:
    assert subpackage_of(SRC / "core" / "foo.py") == "core"


def test_subpackage_of_nested_file() -> None:
    assert subpackage_of(SRC / "core" / "database" / "telemetry" / "foo.py") == "core/database/telemetry"


def test_subpackage_of_deeply_nested_file() -> None:
    assert (
        subpackage_of(SRC / "core" / "database" / "telemetry" / "exporters" / "foo.py")
        == "core/database/telemetry/exporters"
    )


def test_subpackage_of_root_file() -> None:
    assert subpackage_of(SRC / "foo.py") == "<root>"


def test_applies_prefix_matches_prefix_and_nested() -> None:
    pred = applies_prefix("core/database/telemetry")
    assert pred("core/database/telemetry")
    assert pred("core/database/telemetry/exporters")
    assert not pred("core")
    assert not pred("core/other")


def test_applies_prefix_top_level_matches_arbitrary_nesting() -> None:
    # A top-level prefix must keep matching files nested under it at any depth — this is
    # what preserves backward compatibility now that subpackage_of() resolves nested paths instead
    # of always collapsing to the top-level package name.
    pred = applies_prefix("bus")
    assert pred("bus")
    assert pred("bus/predicates")
    assert pred("bus/predicates/deep")


def test_applies_prefix_does_not_match_similar_name() -> None:
    # "core_extra" must not be treated as nested under "core" merely because it starts with
    # the string "core" — applies_prefix() requires a "/" separator, not a bare substring match.
    pred = applies_prefix("core")
    assert not pred("core_extra")


def test_applies_outside_negates_prefix() -> None:
    pred = applies_outside("testing")
    assert not pred("testing")
    assert not pred("testing/helpers")
    assert pred("core")


def test_nested_rule_scopes_to_prefix_not_siblings() -> None:
    # Proves a Rule can be scoped to a nested module path independently of sibling files
    # under the same top-level package, rather than only a whole top-level layer.
    rule = Rule(
        name="telemetry-example",
        applies=applies_prefix("core/database/telemetry"),
        forbids=lambda _module: True,
        reason="example nested-scoped rule (see #2381)",
    )
    assert rule.applies("core/database/telemetry")
    assert rule.applies("core/database/telemetry/exporters")
    assert not rule.applies("core")
    assert not rule.applies("core/app_lifecycle")


def test_private_access_in_nested_core_layer_exempt() -> None:
    # core/database/telemetry/foo.py resolves to layer "core/database/telemetry" — still exempt from the
    # private-attr rule, since the PRIVATE_ATTR_EXEMPT_PACKAGES check now uses applies_prefix()
    # instead of exact equality against subpackage_of()'s result.
    assert check_source("x = self.hassette._state_proxy\n", "core/database/telemetry/x.py") == []


def test_exempt_package_does_not_match_similar_name() -> None:
    assert is_exempt_subpackage("core/database/telemetry")
    assert not is_exempt_subpackage("core_extra")


def test_model_copy_update_flagged_in_web_layer() -> None:
    src = "resp = model.model_copy(update={'status': 'ok'})\n"
    assert check_source(src, "web/mappers.py") == [(1, f"model-copy-update: {MODEL_COPY_UPDATE_REASON}")]


def test_model_copy_update_flagged_in_runtime_query_service() -> None:
    src = "resp = model.model_copy(update={'status': 'ok'})\n"
    assert check_source(src, "core/runtime_query_service.py") == [(1, f"model-copy-update: {MODEL_COPY_UPDATE_REASON}")]


def test_model_copy_update_not_flagged_outside_scope() -> None:
    # Same call, but in testing/, which builds no served model — deliberately out of scope.
    src = "resp = model.model_copy(update={'status': 'ok'})\n"
    assert check_source(src, "testing/fake_api.py") == []


def test_model_copy_update_not_flagged_in_sibling_core_file() -> None:
    # core/runtime_query_service.py is scoped exactly — a sibling core/ file is not swept in.
    src = "resp = model.model_copy(update={'status': 'ok'})\n"
    assert check_source(src, ANY_CORE_FILE) == []


def test_model_copy_without_update_kwarg_not_flagged() -> None:
    # A bare model_copy() (deep-copy, no field overlay) is not a validation bypass.
    src = "resp = model.model_copy()\n"
    assert check_source(src, "web/mappers.py") == []


def test_in_model_copy_scope_matches_layer_and_exact_file() -> None:
    assert in_model_copy_scope("web/mappers.py")
    assert in_model_copy_scope("web/routes/apps.py")
    assert in_model_copy_scope("core/runtime_query_service.py")
    assert not in_model_copy_scope("core/core.py")
    assert not in_model_copy_scope("testing/fake_api.py")
