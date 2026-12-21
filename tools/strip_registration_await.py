"""Strip ``await`` from bus, scheduler and integration registration calls, and fix the mock assertions on them.

Registration (``bus.on*``, ``bus.add_listener``, ``scheduler.run_*``/``schedule``/``register``/``add_job``/
``remove_all_jobs``, ``integration.add_*``) is synchronous: it returns the ``Subscription``/``Job``/entity
directly, so ``await`` on it raises ``TypeError``. This rewrites ``await <receiver>.<method>(...)`` to
``<receiver>.<method>(...)`` in place, keeping all other formatting.

Mock assertions on a registration method are renamed from their awaited form to their called form
(``bus.on_state_change.assert_awaited_once_with(...)`` -> ``.assert_called_once_with(...)``, ``await_count`` ->
``call_count``, and so on), so tests that mocked registration with ``AsyncMock`` keep asserting what they meant.
The doubles themselves aren't rewritten: an ``AsyncMock()`` standing in for a bus or scheduler should become
``create_autospec(Bus, instance=True)`` / ``create_autospec(Scheduler, instance=True)`` by hand.

A call is rewritten only when its receiver's last name has a ``_``-separated word that is a bus, scheduler or
integration word (``self.bus``, ``harness.scheduler``, ``mock_bus``, ``self._sched``, ``integration``), so names
like ``omnibus`` or ``busy_client`` are left alone. A trailing number is ignored (``bus2``), but a camelCase name
(``busMock``) isn't matched. Aliased receivers (``b = self.bus``) and registrations
wrapped in ``asyncio.gather`` are not rewritten: run the test suite and Pyright afterwards, which flag both.

Directories are walked for ``.py`` and ``.md`` files, skipping hidden directories (``.venv``, ``.git``),
``node_modules``, ``site-packages`` and ``__pycache__``. Markdown files have their ```` ```python ```` blocks
rewritten too. Files are read and written as UTF-8 with their line endings kept.

Usage:
    python strip_registration_await.py PATH [PATH ...]

Exits 1 when a ``.py`` file was skipped because it doesn't parse on the running Python, after naming it.

Only the standard library is used, so the file runs on its own with any Python 3.12+.
"""

import argparse
import ast
import re
import sys
from pathlib import Path
from typing import NamedTuple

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
# Resource lifecycle hooks share the ``on_`` prefix with Bus registration but stay async; tests await them
# on a bus or scheduler (``await scheduler.on_initialize()``).
NON_REGISTRATION_ON_METHODS = frozenset({"on_initialize", "on_shutdown", "on_error"})
RECEIVER_WORDS = frozenset({"bus", "buses", "sched", "scheduler", "schedulers", "integ", "integration", "integrations"})
MARKDOWN_PYTHON_BLOCK = re.compile(r"(```(?:python|py)(?![\w-])[^\n]*\n)(.*?)(```)", re.DOTALL)
# The same line breaks ``ast`` counts (``\r\n``, ``\r``, ``\n``); ``str.splitlines`` also splits on form feeds
# and other separators, which would put ``ast`` line numbers on the wrong line.
LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")
# Kept local rather than shared with tools/lint_helpers.py: this file must run on its own.
SKIPPED_DIR_NAMES = frozenset({"node_modules", "site-packages", "__pycache__"})
AWAIT_KEYWORD = b"await"
MOCK_AWAIT_RENAMES = {
    "assert_awaited": "assert_called",
    "assert_awaited_once": "assert_called_once",
    "assert_awaited_with": "assert_called_with",
    "assert_awaited_once_with": "assert_called_once_with",
    "assert_any_await": "assert_any_call",
    "assert_has_awaits": "assert_has_calls",
    "assert_not_awaited": "assert_not_called",
    "await_count": "call_count",
    "await_args": "call_args",
    "await_args_list": "call_args_list",
}


class Edit(NamedTuple):
    """Replace bytes ``start:end`` of line ``lineno`` (1-based) with ``new``."""

    lineno: int
    start: int
    end: int
    new: bytes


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


def is_registration_on_receiver(node: ast.expr) -> bool:
    """Whether ``node`` is ``<receiver>.<registration method>`` on a bus, scheduler or integration receiver."""
    if not isinstance(node, ast.Attribute) or not is_registration_method(node.attr):
        return False
    name = receiver_name(node.value)
    if name is None:
        return False
    return any(re.sub(r"\d+$", "", word.lower()) in RECEIVER_WORDS for word in name.split("_"))


def find_edits(tree: ast.AST, lines: list[bytes]) -> list[Edit]:
    """Return an edit for each registration ``await`` keyword and each awaited mock assertion on one.

    ``ast`` column offsets are UTF-8 byte offsets, so ``lines`` holds each line's bytes. Bytes that don't hold what
    the node says would mean a bug in this tool, so ``check_target`` raises instead of letting a wrong file be written.
    """
    edits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Await) and isinstance(node.value, ast.Call):
            if not is_registration_on_receiver(node.value.func):
                continue
            raw = lines[node.lineno - 1]
            start = node.col_offset
            end = start + len(AWAIT_KEYWORD)
            check_target(raw, node.lineno, start, AWAIT_KEYWORD)
            while raw[end : end + 1] in (b" ", b"\t"):  # the blanks after the keyword go with it
                end += 1
            edits.append(Edit(node.lineno, start, end, b""))
        elif (
            isinstance(node, ast.Attribute)
            and node.attr in MOCK_AWAIT_RENAMES
            and is_registration_on_receiver(node.value)
            and node.end_lineno is not None
            and node.end_col_offset is not None
        ):
            end = node.end_col_offset  # the attribute name is the last thing in the node
            start = end - len(node.attr.encode())
            check_target(lines[node.end_lineno - 1], node.end_lineno, start, node.attr.encode())
            edits.append(Edit(node.end_lineno, start, end, MOCK_AWAIT_RENAMES[node.attr].encode()))
    return edits


def check_target(raw: bytes, lineno: int, start: int, expected: bytes) -> None:
    found = raw[start : start + len(expected)]
    if found != expected:
        raise RuntimeError(f"line {lineno}, byte {start}: expected {expected!r}, found {found!r}")


def strip_source(source: str) -> tuple[str, int]:
    r"""Remove each registration ``await`` keyword (and the blanks after it) and rename awaited mock assertions.

    Only the keyword goes, so ``await (bus.on(...))`` keeps its parentheses and ``await \`` keeps its line
    continuation. Returns the new source and the number of edits made.

    Raises:
        SyntaxError: ``source`` doesn't parse on the running Python.
    """
    tree = ast.parse(source)
    lines = [line.encode() for line in LINE.findall(source)]
    edits = find_edits(tree, lines)
    # Right to left, so each splice leaves the byte offsets of the edits still to come unchanged.
    for edit in sorted(edits, key=lambda edit: (edit.lineno, edit.start), reverse=True):
        raw = lines[edit.lineno - 1]
        lines[edit.lineno - 1] = raw[: edit.start] + edit.new + raw[edit.end :]
    return b"".join(lines).decode(), len(edits)


def strip_markdown(text: str) -> tuple[str, int]:
    """Run ``strip_source`` on each ```` ```python ```` block, including blocks indented under a list or admonition."""
    total = 0

    def fix_block(match: re.Match[str]) -> str:
        nonlocal total
        code = match.group(2)
        fence_indent = code[len(code.rstrip(" ")) :]  # the closing fence's own indent, after the last newline
        code = code[: len(code) - len(fence_indent)]
        lines = LINE.findall(code)
        margin = min((len(ln) - len(ln.lstrip(" ")) for ln in lines if ln.strip()), default=0)
        try:
            new_code, count = strip_source("".join(ln[margin:] if ln.strip() else ln.lstrip(" ") for ln in lines))
        except SyntaxError:  # an illustrative fragment, not runnable code: leave the block as is
            return match.group(0)
        if count:
            code = "".join(ln if not ln.strip() else " " * margin + ln for ln in LINE.findall(new_code))
        total += count
        return match.group(1) + code + fence_indent + match.group(3)

    return MARKDOWN_PYTHON_BLOCK.sub(fix_block, text), total


def is_skipped(path: Path, root: Path) -> bool:
    return any(part.startswith(".") or part in SKIPPED_DIR_NAMES for part in path.relative_to(root).parts[:-1])


def iter_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    return [
        path
        for path in sorted(root.rglob("*"))
        if path.suffix in {".py", ".md"} and path.is_file() and not is_skipped(path, root)
    ]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Strip `await` from Hassette bus, scheduler and integration registration calls, in place."
    )
    parser.add_argument("paths", nargs="+", type=Path, help="files or directories to rewrite")
    args = parser.parse_args(argv)
    missing = [str(path) for path in args.paths if not path.exists()]
    if missing:
        parser.error(f"no such file or directory: {', '.join(missing)}")

    edits = files = unparsed = 0
    for root in args.paths:
        for path in iter_files(root):
            try:
                text = path.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                print(f"{path}: skipped, not UTF-8", file=sys.stderr)
                continue
            try:
                new, count = strip_markdown(text) if path.suffix == ".md" else strip_source(text)
            except SyntaxError as exc:
                print(f"{path}: skipped, can't parse it on Python {sys.version.split()[0]}: {exc.msg}", file=sys.stderr)
                unparsed += 1
                continue
            if count:
                path.write_bytes(new.encode("utf-8"))
                edits += count
                files += 1
                print(f"{path}: {count}")
    print(f"{edits} edits in {files} files", file=sys.stderr)
    if unparsed:
        print(f"{unparsed} files skipped because they don't parse", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
