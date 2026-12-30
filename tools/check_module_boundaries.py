#!/usr/bin/env python3
"""CI guard: enforce the import layer map between hassette packages, and keep imports acyclic.

Nothing in the type checker or test suite stops a lower layer from importing a higher one, so
boundary erosion compiles and passes silently. This guard fails such imports. Detection is
AST-based and covers runtime imports only, including those inside functions. Anything in an
``if TYPE_CHECKING:`` block is exempt, since a type-only import creates no runtime dependency.

**Layer map** (``LAYERS``): the layers of ``hassette``, bottom layer first, each naming its packages
and root modules. A package may import only from layers below its own; packages on the same layer
are independent of each other. Every package and root module must be placed,
so a new one fails the check until someone decides where it belongs. A second entry keyed by a
package (``"hassette.core"``) orders that package's direct children the same way. Files inside a child
(``core/database/``) aren't ordered; only the cycle check covers those.

**Import cycles**: no file may import itself through other files. The layer map already rules out
cycles between packages; this catches them between the files of one package. Importing
``hassette.app.loader`` also runs ``hassette/app/__init__.py``, but that isn't counted as an import
of ``hassette.app``: every package whose ``__init__`` re-exports its own modules would be a cycle.

**Named rules** (``RULES``) cover the imports the map can't express: a package outside ``hassette``,
or one subpackage of a package that is otherwise allowed (``bus`` and ``events.hass``).

None of the import checks has an escape hatch or a baseline. A module that needs something from a
higher layer signals misplaced code; ``FIX_FOOTER`` lists the ways out. ``scheduler`` depending on
``SchedulerServiceProtocol`` is an example of the ``Protocol`` one.

This guard also forbids **private-attribute reach-through** into the Hassette core
object — ``hassette._foo`` / ``self.hassette._foo`` — anywhere outside ``core/``
and the ``testing/`` test harness (#1091). Subsystems should read public
properties, not private slots: the audit found the reach-throughs guarded null
state divergently and that ``python -O`` strips their ``assert`` guards. Unlike
the import rules, the private-attr rule has an escape hatch — ``PRIVATE_ATTR_ALLOWLIST``
— for a framework internal that legitimately reads private state. Each allowlist entry
is a conscious, auditable exception with a reason.

This guard also forbids **``.model_copy(update=...)`` on a served wire model** within
``MODEL_COPY_UPDATE_SCAN_PATHS`` — the code that builds ``hassette_wire`` response models
by hand (#2385). ``model_copy`` bypasses the model's validators, so overlaying fields onto
an existing instance can ship a response that was never actually validated. This rule is
scoped by file path rather than by package (unlike the import ``Rule``s above) because it targets
one specific file (``core/runtime_query_service.py``) alongside a whole package (``web/``), and
deliberately excludes ``testing/``, which builds no served model.

Usage:
    python tools/check_module_boundaries.py

Always scans every file under src/hassette: a cycle can run through files a commit didn't touch.
"""

import ast
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cache
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import NamedTuple

from lint_helpers import REPO_ROOT, iter_py_files, run_check

SRC = REPO_ROOT / "src" / "hassette"

#: The layer map, bottom layer first, keyed by the package whose direct children it orders.
#: ``__init__`` is that package's own ``__init__.py``. See the module docstring for the rules.
LAYERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "hassette": (
        (
            "const",
            "types",
            "exceptions",
            "clock",
            "dispatch_slots",
            "error_context",
            "pipeline_counters",
            "startup_clock",
        ),
        ("schemas", "context", "commands", "execution_mode"),
        ("utils",),
        ("di", "events", "models", "store", "logging_processors"),
        ("conversion", "logging_"),
        ("config", "event_handling", "resources", "logging_setup"),
        ("api", "integration", "scheduler", "state_manager", "task_bucket"),
        ("bus",),
        ("app",),
        ("web",),
        ("core",),
        ("__init__",),
        ("server",),
        ("cli",),
        ("testing", "__main__"),
    ),
    # Each file sits on the lowest layer its imports allow, except the group just below ``core``: those are
    # wired up only by ``core`` or the server, so nothing else in ``core/`` should import them.
    "hassette.core": (
        (
            "block_io_guard",
            "dispatch_tracker",
            "duration_hold_adapters",
            "event_filter",
            "event_stream_service",
            "execution_context",
            "execution_record",
            "ha_core_config",
            "hook_runs",
            "observer_list",
            "registration",
            "retry_policy",
            "service_failure",
            "service_parts",
            "sync_executor",
        ),
        (
            "api_resource",
            "database",
            "execution_pipeline",
            "execution_record_builder",
            "loop_watchdog",
            "sync_executor_service",
        ),
        (
            "api_write_recorder",
            "integration_store",
            "listener_miss_recorder",
            "logging_service",
            "registration_ids",
            "scheduler_dispatch",
            "websocket",
        ),
        ("command_executor", "integration_service", "owned_state_snapshot", "state_proxy_sync"),
        ("bus_service", "owned_state_snapshot_cli", "state_proxy_write_hints"),
        ("scheduler_service",),
        ("state_proxy",),
        ("app_lifecycle",),
        ("runtime_query_service",),
        ("file_watcher", "hassette_accessors", "startup_tasks", "web_api_service", "web_ui_watcher"),
        ("core",),
        ("__init__",),
    ),
}

#: Violation message for an import that breaks the layer map.
LAYER_MSG_TEMPLATE = (
    "layer-map: imports {module} — {target} is {relation} {importer} in LAYERS, so {importer} may not import it"
)
#: Violation message for a package or root module that ``LAYERS`` doesn't place.
UNPLACED_MSG_TEMPLATE = (
    "layer-map: {child} has no place in LAYERS[{container!r}] — add it in tools/check_module_boundaries.py, "
    "on a layer above everything it imports and below everything that imports it"
)

#: Printed after any violation list.
FIX_FOOTER = """\
Fixing a layer-map violation:
  - only needed for annotations: import it under `if TYPE_CHECKING:`
  - shared code in the wrong place: move it down to a layer both sides can import
  - a call into a higher layer: depend on a Protocol in hassette.types that the higher layer satisfies
  - `__init__` in the message means a package's __init__.py: import the name from the module that defines it
Fixing an import-cycle: remove any one import in the chain, in the same ways. A package name in the chain means
its __init__.py; import from the defining module instead. One cycle is reported per run, so rerun after a fix."""

#: Packages that own or legitimately wire Hassette internals, so reading ``hassette._foo``
#: there is not a reach-through. ``core`` is where ``Hassette`` lives; ``testing`` is the test
#: harness location, whose whole job is assembling real components from their private slots.
#: Matched via ``is_exempt_subpackage()`` as a nested-prefix, so ``core/database/telemetry`` is exempt too.
PRIVATE_ATTR_EXEMPT_PACKAGES = frozenset({"core", "testing"})
#: Reason shown for a private-attr reach-through violation.
PRIVATE_ATTR_REASON = (
    "subsystem code must not read private attributes of the Hassette core object; "
    "use a public property (or add a reasoned PRIVATE_ATTR_ALLOWLIST entry for genuine internals)"
)
#: Violation message for a private-attr reach-through; ``{attr}`` is the private name accessed.
#: The single source of truth shared by ``check_source`` and the test suite, so the two cannot drift.
PRIVATE_ATTR_MSG_TEMPLATE = f"private-attr-reach-through: accesses hassette.{{attr}} — {PRIVATE_ATTR_REASON}"
#: (src-relative POSIX path, private attr name) pairs allowed to reach into ``hassette._foo``.
#: Each is a conscious exception for a genuine framework internal with no guarded public
#: property to route through.
PRIVATE_ATTR_ALLOWLIST: frozenset[tuple[str, str]] = frozenset()
#: Top-level packages the layer map or a ``Rule`` below covers. ``runtime_imports`` only collects
#: imports rooted in one of these.
WATCHED_ROOTS: frozenset[str] = frozenset({"hassette", "tests", "hassette_client"})
#: src-relative POSIX paths scanned for ``.model_copy(update=...)`` on a served wire model.
#: A bare name with no ``/`` matches a whole top-level package (``"web"`` matches every file
#: under ``web/``); a full path matches exactly that file. ``testing/`` is deliberately not
#: included: it builds no served wire model (#2385).
MODEL_COPY_UPDATE_SCAN_PATHS: frozenset[str] = frozenset({"web", "core/runtime_query_service.py"})
#: Violation message for a ``.model_copy(update=...)`` call in scope.
MODEL_COPY_UPDATE_REASON = (
    "model_copy(update=...) bypasses the model's validators; build served wire models "
    "through their real constructor instead (#2385)"
)


@dataclass(frozen=True)
class Rule:
    """A forbidden-import boundary.

    ``applies`` decides whether the rule governs a source file's subpackage; ``forbids``
    decides whether an imported module name violates it.
    """

    name: str
    applies: Callable[[str], bool]
    forbids: Callable[[str], bool]
    reason: str


def is_within(module: str, package: str) -> bool:
    """Return whether dotted ``module`` is ``package`` or anything inside it."""
    return module == package or module.startswith(f"{package}.")


def forbids_prefix(prefix: str) -> Callable[[str], bool]:
    """Return a ``Rule.forbids`` predicate matching ``prefix`` or any submodule of it.

    The general form ``forbids_package`` builds on, for rules that forbid a package outside
    ``hassette`` (``tests.support``, ``hassette_client``).
    """
    return lambda module: is_within(module, prefix)


def forbids_package(pkg: str) -> Callable[[str], bool]:
    """Return a ``Rule.forbids`` predicate matching ``hassette.<pkg>`` or any submodule of it.

    ``pkg`` can be nested (``events.hass``).
    """
    return forbids_prefix(f"hassette.{pkg}")


def applies_prefix(prefix: str) -> Callable[[str], bool]:
    """Return a ``Rule.applies`` predicate matching subpackage ``prefix`` or any nested under it.

    ``subpackage_of()`` resolves a file to its full nested path (``core/database/telemetry``, not just
    ``core``), so a rule governing the top-level package ``"bus"`` needs this to keep matching
    files nested under ``bus/`` (``bus/predicates/foo.py`` → ``"bus/predicates"``) — an
    exact-equality ``applies`` would silently stop covering nested files the moment a top-level
    package grows subdirectories. A rule that wants a narrower, nested-only scope passes a
    nested prefix directly (``applies_prefix("core/database/telemetry")``), which does not match sibling
    files directly under ``core/``.
    """
    return lambda subpackage: subpackage == prefix or subpackage.startswith(f"{prefix}/")


def applies_outside(prefix: str) -> Callable[[str], bool]:
    """Return a ``Rule.applies`` predicate matching any subpackage NOT ``prefix`` or nested under it.

    The negation of ``applies_prefix``, for isolation rules (like ``no-hassette-client``)
    that govern every package except one.
    """
    inside = applies_prefix(prefix)
    return lambda subpackage: not inside(subpackage)


def is_exempt_subpackage(subpackage: str) -> bool:
    """Return whether ``subpackage`` (or an ancestor of it) is in ``PRIVATE_ATTR_EXEMPT_PACKAGES``."""
    return any(applies_prefix(exempt)(subpackage) for exempt in PRIVATE_ATTR_EXEMPT_PACKAGES)


RULES: list[Rule] = [
    Rule(
        name="bus-no-ha-events",
        applies=applies_prefix("bus"),
        forbids=forbids_package("events.hass"),
        reason="bus is a generic pub/sub kernel; HA event types are injected from core (#1136)",
    ),
    Rule(
        name="testing-isolation",
        applies=applies_prefix("testing"),
        forbids=forbids_prefix("tests.support"),
        reason="hassette.testing must not import tests.support (one-way dependency, #1333)",
    ),
    Rule(
        name="no-hassette-client",
        applies=applies_outside("cli"),
        forbids=forbids_prefix("hassette_client"),
        reason=(
            "only hassette.cli may import hassette_client; the framework and server never depend on the client (#3302)"
        ),
    ),
]


def subpackage_of(path: Path) -> str:
    """Return the nested subpackage path a source file belongs to, '/'-joined.

    Resolves the full path under ``SRC`` (``core/database/telemetry`` for a file under
    ``src/hassette/core/database/telemetry/``, not just ``core``), so a ``Rule.applies`` predicate can
    target a nested module independently of its siblings. Pair with ``applies_prefix()`` to
    match a subpackage and everything nested under it. A file
    directly under ``SRC`` (no subpackage) resolves to ``"<root>"``.
    """
    rel = path.relative_to(SRC)
    return "/".join(rel.parts[:-1]) if len(rel.parts) > 1 else "<root>"


def package_of(path: Path) -> str:
    """Return the dotted package a file's relative imports resolve against.

    ``src/hassette/app/loader.py`` and ``src/hassette/app/__init__.py`` both anchor
    at ``hassette.app`` — the package is every path part except the file stem.
    """
    rel = path.relative_to(SRC.parent).with_suffix("")  # e.g. hassette/app/loader
    return ".".join(rel.parts[:-1])


def module_of(path: Path) -> str:
    """Return a file's dotted module name; a package's ``__init__.py`` is the package itself."""
    package = package_of(path)
    return package if path.stem == "__init__" else f"{package}.{path.stem}"


@cache
def modules_under(src: Path) -> frozenset[str]:
    """Return the dotted name of every module and package in the ``src`` package."""
    return frozenset(module_of(path) for path in iter_py_files(src.parent, [src.name]))


def layer_position(container: str, module: str) -> tuple[str, int | None]:
    """Return which child of ``container`` holds ``module``, and that child's index in ``LAYERS``.

    The index is None when the child isn't placed. ``module`` must be ``container`` or inside it;
    ``container`` itself is its ``__init__`` child.
    """
    child = module.removeprefix(container).lstrip(".").split(".", 1)[0] or "__init__"
    index = next((i for i, layer in enumerate(LAYERS[container]) if child in layer), None)
    return child, index


def layer_violations(importer: str, imports: Iterable[tuple[int, str]]) -> list[tuple[int, str]]:
    """Return (lineno, message) for each import that breaks a layer map governing ``importer``.

    An unplaced importer is one violation on line 1. An unplaced target isn't reported here,
    since its own files are.
    """
    out: list[tuple[int, str]] = []
    for container in LAYERS:
        if not is_within(importer, container):
            continue
        importer_child, importer_index = layer_position(container, importer)
        if importer_index is None:
            out.append((1, UNPLACED_MSG_TEMPLATE.format(child=importer_child, container=container)))
            continue
        for lineno, module in imports:
            if not is_within(module, container):
                continue
            target_child, target_index = layer_position(container, module)
            if target_child == importer_child or target_index is None or target_index < importer_index:
                continue
            relation = "on the same layer as" if target_index == importer_index else "above"
            message = LAYER_MSG_TEMPLATE.format(
                module=module, target=target_child, relation=relation, importer=importer_child
            )
            out.append((lineno, message))
    return out


def type_checking_ranges(tree: ast.AST) -> list[tuple[int, int]]:
    """Return line spans of the statements inside ``if TYPE_CHECKING:`` blocks.

    Imports within these spans are exempt. Only the ``if`` body is collected — an
    ``else`` branch runs at runtime, so spanning the whole ``if`` node (which would
    cover the ``else``) would wrongly exempt runtime imports there.
    """
    ranges: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        is_tc = (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
            isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
        )
        if is_tc:
            ranges.extend((stmt.lineno, stmt.end_lineno or stmt.lineno) for stmt in node.body)
    return ranges


def resolved_from_module(node: ast.ImportFrom, package: str) -> str | None:
    """Resolve the ``from`` target of an ``ImportFrom`` to an absolute dotted module.

    Absolute imports return ``node.module`` unchanged. Relative imports are resolved
    against ``package`` (``from ..testing import x`` inside ``hassette.core`` →
    ``hassette.testing``). Returns None when the level climbs above the root.
    """
    if node.level == 0:
        return node.module
    base = package.split(".")
    drop = node.level - 1
    if drop >= len(base):
        return None  # climbs to or above the root package — Python rejects this too
    anchor = base[: len(base) - drop] if drop else base
    return ".".join([*anchor, *(node.module.split(".") if node.module else [])])


def dynamic_import_aliases(tree: ast.AST) -> frozenset[str]:
    """Return bound names introduced by ``from importlib import import_module`` (or
    ``__import__``), honoring ``as`` aliasing.

    ``from importlib import import_module`` then calling the bound name has an
    ``ast.Name`` callee, not the ``ast.Attribute`` form ``importlib.import_module(...)``
    — ``dynamic_import_target`` needs these names to recognize that form as the same
    escape hatch (#1881 review finding).
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "importlib":
            names.update(
                alias.asname or alias.name for alias in node.names if alias.name in ("import_module", "__import__")
            )
    return frozenset(names)


def dynamic_import_target(node: ast.Call, bound_names: frozenset[str]) -> str | None:
    """Return the literal target module of a dynamic-import call, or None.

    Matches ``importlib.import_module("x")``, ``importlib.__import__("x")``, bare
    ``__import__("x")``, and a bound name from ``from importlib import import_module``
    (``bound_names``, from `dynamic_import_aliases`) — the ways to import a module by
    string name at runtime, which bypass every static ``import``/``from`` form
    ``runtime_imports`` otherwise looks for. Returns None for calls with no positional
    argument, a non-literal argument (can't resolve statically — not flagged, since
    there's nothing to check), or a different callee.
    """
    func = node.func
    is_dynamic_callee = (isinstance(func, ast.Name) and (func.id == "__import__" or func.id in bound_names)) or (
        isinstance(func, ast.Attribute) and func.attr in ("import_module", "__import__")
    )
    if not is_dynamic_callee or not node.args:
        return None
    arg = node.args[0]
    return arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else None


def imported_modules(module: str, names: list[str], known: frozenset[str]) -> list[str]:
    """Return the modules ``from <module> import <names>`` depends on.

    A name that is itself a hassette module is the real target (``from hassette import testing``
    depends on ``hassette.testing``); any other name comes from ``module``. The files on disk say which
    it is for ``hassette``. For the other watched roots, whose files aren't scanned, a name imported from
    the bare root is taken to be a submodule (``from tests import support``).
    """
    if module.split(".", 1)[0] != SRC.name:
        if module not in WATCHED_ROOTS:
            return [module]
        return [f"{module}.{name}" for name in names if name != "*"] or [module]
    submodules = [f"{module}.{name}" for name in names if f"{module}.{name}" in known]
    names_from_module = len(submodules) < len(names)
    return [module, *submodules] if names_from_module else submodules


@cache
def runtime_imports(source: str, package: str, known: frozenset[str]) -> tuple[tuple[int, str], ...]:
    """Return (lineno, imported module) for every runtime import rooted in a watched package.

    Watched roots are ``WATCHED_ROOTS`` (``hassette``, ``tests``, ``hassette_client``).
    ``package`` is the importing module's dotted package, used to resolve relative imports,
    and ``known`` is every module in the tree (``modules_under``).

    Covers static ``import``/``from`` statements and dynamic ``importlib.import_module``/``__import__``
    calls with an absolute string-literal argument — a rule with no escape hatch needs both, since a
    dynamic import is still a real runtime dependency.

    Cached because the per-file checks and the import graph both need it.
    """
    tree = ast.parse(source)
    tc_ranges = type_checking_ranges(tree)
    bound_dynamic_names = dynamic_import_aliases(tree)

    def in_type_checking(lineno: int) -> bool:
        return any(start <= lineno <= end for start, end in tc_ranges)

    def is_watched(module: str) -> bool:
        return module.split(".", 1)[0] in WATCHED_ROOTS

    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not in_type_checking(node.lineno):
            module = resolved_from_module(node, package)
            if module and is_watched(module):
                names = [alias.name for alias in node.names]
                out.extend((node.lineno, target) for target in imported_modules(module, names, known))
        elif isinstance(node, ast.Import) and not in_type_checking(node.lineno):
            out.extend((node.lineno, alias.name) for alias in node.names if is_watched(alias.name))
        elif isinstance(node, ast.Call) and not in_type_checking(node.lineno):
            target = dynamic_import_target(node, bound_dynamic_names)
            if target and is_watched(target):
                out.append((node.lineno, target))
    return tuple(out)


def is_private_attr(name: str) -> bool:
    """True for a single-underscore private name (``_foo``), not a dunder or mangled name.

    ``_loop_thread_id`` matches; ``__init__`` and ``__slots`` do not. The reach-through the
    audit documents is single-underscore private slots, not name-mangled or dunder members.
    """
    return name.startswith("_") and not name.startswith("__")


def value_is_hassette(value: ast.expr) -> bool:
    """True when an attribute's value refers to the Hassette core object.

    Matches the bare name ``hassette`` and any attribute access ending in ``.hassette``
    (``self.hassette``, ``app.hassette``) — the documented ``hassette._foo`` reach-through.
    Own-private access such as ``self._foo`` does not match, so it is never flagged.
    """
    if isinstance(value, ast.Name):
        return value.id == "hassette"
    return isinstance(value, ast.Attribute) and value.attr == "hassette"


def private_hassette_accesses(tree: ast.AST) -> list[tuple[int, str]]:
    """Return (lineno, attr) for every ``hassette._private`` attribute access in the tree."""
    return [
        (node.lineno, node.attr)
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and is_private_attr(node.attr) and value_is_hassette(node.value)
    ]


def in_model_copy_scope(rel_path: str) -> bool:
    """True when ``rel_path`` falls under ``MODEL_COPY_UPDATE_SCAN_PATHS``.

    A bare entry (no ``/``) matches the whole top-level package (``"web"`` matches
    ``web/anything.py``); a full path matches only that exact file.
    """
    return any(
        rel_path == scanned or (("/" not in scanned) and rel_path.startswith(f"{scanned}/"))
        for scanned in MODEL_COPY_UPDATE_SCAN_PATHS
    )


def model_copy_update_calls(tree: ast.AST) -> list[int]:
    """Return line numbers of every ``<expr>.model_copy(update=...)`` call in the tree.

    Matches any receiver — the rule is a blanket ban within scope, not tied to a specific
    model type, since resolving the receiver's static type would need more than AST parsing.
    """
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "model_copy"
        and any(kw.arg == "update" for kw in node.keywords)
    ]


def check_source(source: str, rel_path: str) -> list[tuple[int, str]]:
    """Return sorted (1-based line number, message) for every violation in one file's source.

    ``rel_path`` is the file's POSIX path under ``src/hassette`` (``core/database/telemetry/foo.py``). It
    decides the file's place in the layer map, how its relative imports resolve, and which path-scoped rules apply.
    """
    path = SRC / rel_path
    subpackage = subpackage_of(path)
    tree = ast.parse(source)
    imports = runtime_imports(source, package_of(path), modules_under(SRC))
    import_violations = [
        (lineno, f"{rule.name}: imports {module} — {rule.reason}")
        for lineno, module in imports
        for rule in RULES
        if rule.applies(subpackage) and rule.forbids(module)
    ]
    private_attr_violations = [
        (lineno, PRIVATE_ATTR_MSG_TEMPLATE.format(attr=attr))
        for lineno, attr in private_hassette_accesses(tree)
        if (rel_path, attr) not in PRIVATE_ATTR_ALLOWLIST
    ]
    private_violations = [] if is_exempt_subpackage(subpackage) else private_attr_violations
    model_copy_violations = (
        [(lineno, f"model-copy-update: {MODEL_COPY_UPDATE_REASON}") for lineno in model_copy_update_calls(tree)]
        if in_model_copy_scope(rel_path)
        else []
    )
    return sorted(
        layer_violations(module_of(path), imports) + import_violations + private_violations + model_copy_violations
    )


def check_file(path: Path) -> list[tuple[int, str]]:
    """Return sorted (1-based line number, message) for every single-file violation in ``path``."""
    return check_source(path.read_text(), path.relative_to(SRC).as_posix())


class CycleViolation(NamedTuple):
    """An import cycle, reported at the first import in its chain."""

    importer: str
    lineno: int
    message: str


def import_graph(paths: Iterable[Path]) -> dict[str, dict[str, int]]:
    """Map each file's module to the hassette modules it imports, with the line of the first import."""
    known = modules_under(SRC)
    graph: dict[str, dict[str, int]] = {}
    for path in paths:
        module = module_of(path)
        edges = graph.setdefault(module, {})
        for lineno, target in runtime_imports(path.read_text(), package_of(path), known):
            if target in known and target != module:
                edges[target] = min(lineno, edges.get(target, lineno))
    return graph


def find_cycle(graph: dict[str, dict[str, int]]) -> list[str] | None:
    """Return one import cycle as modules in import order, ending with the first one, or None."""
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        # graphlib lists each module before the one that imports it; reversed, each imports the next.
        return list(reversed(exc.args[1]))
    return None


def cycle_violation(paths: Iterable[Path]) -> CycleViolation | None:
    """Return one import cycle among ``paths``, or None. ``graphlib`` finds one at a time."""
    graph = import_graph(paths)
    cycle = find_cycle(graph)
    if cycle is None:
        return None
    importer, imported = cycle[:2]
    return CycleViolation(importer, graph[importer][imported], f"import-cycle: {' -> '.join(cycle)}")


def iter_paths() -> list[Path]:
    """Return every .py file under src/hassette, sorted for stable output."""
    return iter_py_files(SRC.parent, [SRC.name])


def main() -> int:
    paths = iter_paths()
    cycle = cycle_violation(paths)

    def check(path: Path) -> list[tuple[int, str]]:
        in_cycle = [(cycle.lineno, cycle.message)] if cycle is not None and module_of(path) == cycle.importer else []
        return sorted(check_file(path) + in_cycle)

    return run_check(
        paths,
        REPO_ROOT,
        check,
        summary="module-boundary violation(s)",
        ok=(
            f"the layer map holds and no imports are circular across {len(paths)} files; "
            f"no violations of {len(RULES)} named import rule(s), the private-attr rule or the model-copy-update rule."
        ),
        footer=FIX_FOOTER,
    )


if __name__ == "__main__":
    sys.exit(main())
