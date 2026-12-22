#!/usr/bin/env python3
"""CI guard: enforce keyword-only, no-default ``name`` on Bus/Scheduler registration methods.

Bus and Scheduler registration methods (``on_state_change``, ``schedule``, ``run_in``,
etc.) require a stable ``name`` for DB-registered listeners and jobs — see
``ListenerNameRequiredError`` / ``SchedulerNameRequiredError``. Both the Pyright contract
and the runtime guard depend on ``name`` staying keyword-only with no default; a future
edit that reintroduces a default or drops the ``*`` would silently reopen the positional-
arg and optional-name regressions those checks were built to close.

Detection is AST-based, following the same visitor pattern as the other ``check_*.py`` scripts
in this directory (see ``check_module_boundaries.py`` for another example). For every public
method (not
``_``-prefixed) defined directly on a class in the scanned files, a parameter literally
named ``name`` is checked for two invariants:

1. ``name`` is keyword-only (appears in ``ast.arguments.kwonlyargs``, which only happens
   when a bare ``*`` or ``*args`` precedes it in the signature) rather than positional.
2. The keyword-only ``name`` has no default value (its ``kw_defaults`` entry is ``None``).

Methods without a ``name`` parameter at all (``on_error``, ``remove_job``, ...) are not
flagged — the scan is structural, not name-prefix-based.

One narrow, explicit exemption exists: ``Bus.wait_for`` (design/specs/112-wait-for-bus).
Unlike the stable, DB-persisted, restart-surviving listeners every other registration
method creates, ``wait_for``'s listener is a one-shot future-bridge whose name is either
auto-generated fresh per call (``_wait_for_<id(fut)>``) or, when user-provided, never
relied on for cross-restart identity the way ``ListenerNameRequiredError`` enforces
elsewhere. The exemption is by (class, method) pair, not a general escape hatch — every
other current and future Bus/Scheduler method still requires a keyword-only, no-default
``name``.

Usage:
    python tools/check_registration_signatures.py

No arguments — the scanned files (``TARGET_FILES``: the modules that define ``Bus``, ``Scheduler`` and
their mixins) are hardcoded, matching the design's fixed scope.
"""

import ast
import sys
from pathlib import Path

from lint_helpers import REPO_ROOT, run_check

TARGET_FILES = [
    REPO_ROOT / "src" / "hassette" / "bus" / "bus.py",
    REPO_ROOT / "src" / "hassette" / "bus" / "listener_registry.py",
    REPO_ROOT / "src" / "hassette" / "bus" / "entity_subscriptions.py",
    REPO_ROOT / "src" / "hassette" / "bus" / "event_shortcuts.py",
    REPO_ROOT / "src" / "hassette" / "scheduler" / "scheduler.py",
    REPO_ROOT / "src" / "hassette" / "scheduler" / "convenience.py",
    REPO_ROOT / "src" / "hassette" / "scheduler" / "job_management.py",
]

EXEMPT_METHODS = frozenset({("Bus", "wait_for")})
"""(class_name, method_name) pairs explicitly exempted from the optional-name check.

See the module docstring for why ``Bus.wait_for`` is here. Do not add entries to this set
without an equivalent design-level justification — the default posture is zero exemptions.
"""


def _check_method(node: ast.FunctionDef | ast.AsyncFunctionDef, class_name: str) -> tuple[int, str] | None:
    """Return a (lineno, message) violation for ``node`` if its ``name`` param is misdeclared."""
    if (class_name, node.name) in EXEMPT_METHODS:
        return None

    args = node.args
    positional_names = {a.arg for a in (*args.posonlyargs, *args.args)}

    if "name" in positional_names:
        return (node.lineno, f"{class_name}.{node.name}: 'name' parameter must be keyword-only (add '*' before it)")

    kwonly_names = [a.arg for a in args.kwonlyargs]
    if "name" not in kwonly_names:
        return None

    default = args.kw_defaults[kwonly_names.index("name")]
    if default is not None:
        return (node.lineno, f"{class_name}.{node.name}: 'name' parameter must not have a default value")

    return None


def check_file(path: Path) -> list[tuple[int, str]]:
    """Return a sorted list of (1-based line number, message) violations in ``path``."""
    source = path.read_text()
    tree = ast.parse(source)

    violations: list[tuple[int, str]] = []
    for class_node in ast.walk(tree):
        if not isinstance(class_node, ast.ClassDef):
            continue
        for item in class_node.body:
            if not isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) or item.name.startswith("_"):
                continue
            violation = _check_method(item, class_node.name)
            if violation is not None:
                violations.append(violation)

    return sorted(violations)


def main() -> int:
    return run_check(
        TARGET_FILES,
        REPO_ROOT,
        check_file,
        summary="registration method(s) with a misdeclared 'name' parameter",
        ok="all Bus/Scheduler registration methods declare 'name' correctly (keyword-only, no default).",
        footer=(
            "A 'name' parameter on a Bus/Scheduler registration method must be keyword-only\n"
            "(after '*') with no default value, matching the required-name API contract."
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
