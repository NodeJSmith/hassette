"""Strip ``await`` from bus, scheduler and integration registration calls.

Registration (``bus.on*``, ``bus.add_listener``, ``scheduler.run_*``/``schedule``/``register``/``add_job``/
``remove_all_jobs``, ``integration.add_*``) is synchronous: it returns the ``Subscription``/``Job``/entity
directly, so ``await`` on it raises ``TypeError``. This rewrites ``await <receiver>.<method>(...)`` to
``<receiver>.<method>(...)`` in place, keeping all other formatting.

A call is rewritten only when its receiver's last name contains ``bus``, ``sched`` or ``integ``
(``self.bus``, ``harness.scheduler``, ``integ``). Aliased receivers and registrations wrapped in
``asyncio.gather`` are not rewritten: run the test suite and Pyright afterwards, which flag both.

Usage:
    uv run python tools/strip_registration_await.py PATH [PATH ...]
"""

import ast
import re
import sys
from pathlib import Path

REGISTRATION_METHODS = frozenset(
    {
        "add_listener",
        "add_job",
        "register",
        "schedule",
        "run_in",
        "run_once",
        "run_every",
        "run_minutely",
        "run_hourly",
        "run_daily",
        "run_cron",
        "remove_all_jobs",
        "add_button",
        "add_switch",
        "add_sensor",
        "add_binary_sensor",
    }
)
NON_REGISTRATION_ON_METHODS = frozenset({"on_initialize", "on_shutdown", "on_error"})
RECEIVER_PATTERN = re.compile(r"(bus|sched|integ)", re.IGNORECASE)
MARKDOWN_PYTHON_BLOCK = re.compile(r"(```py(?:thon)?[^\n]*\n)(.*?)(```)", re.DOTALL)


def is_registration_method(name: str) -> bool:
    if name in REGISTRATION_METHODS:
        return True
    return (name == "on" or name.startswith("on_")) and name not in NON_REGISTRATION_ON_METHODS


def receiver_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def await_spans(tree: ast.AST) -> list[tuple[int, int, int]]:
    """Return ``(lineno, col, end_col_of_keyword)`` for each ``await`` keyword to remove."""
    spans = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Await) or not isinstance(node.value, ast.Call):
            continue
        func = node.value.func
        if not isinstance(func, ast.Attribute) or not is_registration_method(func.attr):
            continue
        name = receiver_name(func.value)
        if name is None or name == "sync" or not RECEIVER_PATTERN.search(name):
            continue
        spans.append((node.lineno, node.col_offset, node.value.col_offset if node.value.lineno == node.lineno else -1))
    return spans


def strip_source(source: str) -> tuple[str, int]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source, 0
    lines = source.splitlines(keepends=True)
    spans = sorted(await_spans(tree), reverse=True)
    for lineno, col, value_col in spans:
        line = lines[lineno - 1]
        # ast column offsets are UTF-8 byte offsets
        raw = line.encode()
        end = value_col if value_col != -1 else col + len("await ")
        if raw[col : col + 5] != b"await":
            continue
        lines[lineno - 1] = (raw[:col] + raw[end:]).decode()
    return "".join(lines), len(spans)


def strip_markdown(text: str) -> tuple[str, int]:
    total = 0

    def fix_block(match: re.Match[str]) -> str:
        nonlocal total
        body = match.group(2)
        new_body, count = strip_source(body)
        if count == 0:
            # Docs snippets are often fragments with top-level ``await``; parse them inside a coroutine.
            wrapped = "async def _snippet():\n" + "".join(f"    {ln}" for ln in body.splitlines(keepends=True))
            new_wrapped, count = strip_source(wrapped)
            if count:
                new_body = "".join(ln[4:] for ln in new_wrapped.splitlines(keepends=True)[1:])
        total += count
        return match.group(1) + new_body + match.group(3)

    return MARKDOWN_PYTHON_BLOCK.sub(fix_block, text), total


def main(paths: list[str]) -> int:
    changed = 0
    for root in paths:
        root_path = Path(root)
        files = [root_path] if root_path.is_file() else sorted(root_path.rglob("*"))
        for path in files:
            if path.suffix not in {".py", ".md"} or not path.is_file():
                continue
            text = path.read_text()
            new, count = strip_markdown(text) if path.suffix == ".md" else strip_source(text)
            if count and new != text:
                path.write_text(new)
                changed += count
                print(f"{path}: {count}")
    print(f"removed {changed} awaits", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
