#!/usr/bin/env python3
"""CI guard: flag TypeScript copied into 3+ places in ``frontend/src``, in one file or across many.

Python is covered by house-lint's HSL104 (see ``[tool.house-lint]`` in pyproject.toml), which only
reads Python. This is its frontend half. It uses the same detector (jscpd, installed and pinned by
the ``house-lint[duplicates]`` extra) and the same grouping of copies, but its own size threshold and
its own rule for what counts as new. The ``gates:duplicates`` mise task runs both.

Two copies are often parallel structure on purpose; a third usually means the block should have
been extracted. Imports never count, since no helper can remove a repeated import.

To keep copies on purpose, wrap each one you're adding in jscpd's own markers, and say why:

    // jscpd:ignore-start - <reason>
    ...block...
    // jscpd:ignore-end

Between JSX elements, write them as ``{/* jscpd:ignore-start - <reason> */}``; a ``//`` line there
renders as text. A wrapped copy isn't counted.

Usage:
    python tools/check_duplicate_code.py              # report every group, new or old
    python tools/check_duplicate_code.py <base-ref>   # fail only on groups added since the merge-base

Both scan the checked-out files, all of `frontend/src` each time, because a changed file can copy
an unchanged one.
"""

import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from house_lint.jscpd import ClonePair, Fragment
from house_lint.rules.duplicate_code import clusters
from lint_helpers import REPO_ROOT, git_merge_base

SCAN_PATH = "frontend/src"

# Of the sizes tried on past frontend commits, 40 dropped most matches on short test boilerplate that
# 20 and 30 report, and still caught a block repeated across components that 50 missed.
MIN_TOKENS = 40
MIN_LINES = 5
MIN_OCCURRENCES = 3
# A base copy and a head copy are the same block, possibly edited, when at least this share of the
# shorter one's lines is also in the other.
SAME_BLOCK_LINE_SHARE = 0.5

IGNORE_GLOBS = ["**/generated-types.ts", "**/ws-types.ts", "**/*.d.ts", "**/*.generated.ts"]
# Skips top-level import statements. jscpd splits this option on commas, so the pattern can't contain one.
IMPORT_PATTERN = r"(?m)^import\s[^;]*;"

JSCPD_TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class Copy:
    """One copy of a duplicated block: where it is, and its distinct lines.

    ``lines`` ignores indentation and leaves out lines that are only punctuation, which any two
    blocks share.
    """

    path: Path
    line: int
    end_line: int
    lines: frozenset[str]


def run_jscpd(root: Path) -> list[ClonePair]:
    """Return every clone pair jscpd finds in ``root``'s frontend, with absolute paths.

    Runs jscpd directly because house-lint's own `find_clones` only handles Python.
    """
    with tempfile.TemporaryDirectory(prefix="check-duplicate-code-") as output:
        command = [
            str(Path(sys.executable).parent / "jscpd"),
            str(root / SCAN_PATH),
            "--absolute",
            "--silent",
            # Comments aren't tokens, so a copy with different comments still matches.
            "--mode=weak",
            f"--min-tokens={MIN_TOKENS}",
            f"--min-lines={MIN_LINES}",
            # Without cross-formats, a .ts copy of a .tsx block doesn't count.
            "--format=typescript,tsx",
            "--cross-formats=typescript,tsx",
            f"--ignore={','.join(IGNORE_GLOBS)}",
            f"--ignore-pattern={IMPORT_PATTERN}",
            # A filter that matches no files must not read as "no duplicates".
            "--fail-on-empty",
            "--reporters=json",
            f"--output={output}",
        ]
        result = subprocess.run(
            command, cwd=root, capture_output=True, text=True, timeout=JSCPD_TIMEOUT_SECONDS, check=False
        )
        if result.returncode != 0:
            raise RuntimeError(f"jscpd failed scanning {root} (exit {result.returncode}):\n{result.stderr.strip()}")
        report = json.loads((Path(output) / "jscpd-report.json").read_text())
    return [
        ClonePair(report_fragment(pair["firstFile"]), report_fragment(pair["secondFile"]))
        for pair in report["duplicates"]
    ]


def report_fragment(side: dict) -> Fragment:
    start, end = side["startLoc"], side["endLoc"]
    # jscpd's columns count from 0; Fragment's count from 1.
    return Fragment(Path(side["name"]), start["line"], start["column"] + 1, end["line"], end["column"] + 1)


def find_groups(root: Path) -> list[list[Copy]]:
    """Return each group of at least ``MIN_OCCURRENCES`` copies, sorted by path and line.

    `clusters` merges overlapping matches and joins pairs that share a copy, so the copies in one
    group can differ in length.
    """
    root = root.resolve()
    groups = []
    for cluster in clusters(run_jscpd(root)):
        if len(cluster) < MIN_OCCURRENCES:
            continue
        copies = []
        for found in sorted(cluster, key=lambda occurrence: (occurrence.path, occurrence.line)):
            text = found.path.read_text().splitlines()[found.line - 1 : found.end_line]
            lines = frozenset(line.strip() for line in text if re.search(r"\w", line))
            copies.append(Copy(found.path.relative_to(root), found.line, found.end_line, lines))
        groups.append(copies)
    return sorted(groups, key=lambda group: (group[0].path, group[0].line))


def find_groups_at_ref(ref: str) -> list[list[Copy]]:
    """Return the groups in ``ref``'s own tree, extracted to a throwaway directory."""
    with tempfile.TemporaryDirectory(prefix="check-duplicate-code-base-") as tmp:
        archive = subprocess.run(["git", "archive", ref, SCAN_PATH], cwd=REPO_ROOT, capture_output=True, check=True)
        subprocess.run(["tar", "-x"], cwd=tmp, input=archive.stdout, check=True)
        return find_groups(Path(tmp))


def new_groups(head: list[list[Copy]], base: list[list[Copy]]) -> list[list[Copy]]:
    """Return the head groups that gained copies since the base.

    A head group is old when the base had a group of the same block with at least as many copies.
    Paths play no part, so moving code passes.

    An edit inside a copy can shorten jscpd's match or split one group into several without adding
    a copy, so a base group that no longer exists as it was may account for any number of head
    groups that still share enough lines with it (`is_same_block`). A base group whose copies are
    all still there accounts only for them, so it can't excuse a new group that looks like it.
    """
    changed = [old for old in base if not any(is_intact(old, new) for new in head)]
    return [
        new
        for new in head
        if not any(is_intact(new, old) for old in base) and not any(accounts_for(old, new) for old in changed)
    ]


def is_intact(group: list[Copy], other: list[Copy]) -> bool:
    """Whether every copy in ``group`` is in ``other`` with the same lines, counting repeats."""
    return Counter(copy.lines for copy in group) <= Counter(copy.lines for copy in other)


def accounts_for(base: list[Copy], head: list[Copy]) -> bool:
    return len(base) >= len(head) and any(is_same_block(old, new) for old in base for new in head)


def is_same_block(a: Copy, b: Copy) -> bool:
    shorter = min(len(a.lines), len(b.lines))
    return shorter > 0 and len(a.lines & b.lines) / shorter >= SAME_BLOCK_LINE_SHARE


def format_groups(groups: list[list[Copy]]) -> str:
    return "\n\n".join("\n".join(f"    {copy.path}:{copy.line}-{copy.end_line}" for copy in group) for group in groups)


def main() -> int:
    if len(sys.argv) > 2 or any(arg.startswith("-") for arg in sys.argv[1:]):
        print("Usage: check_duplicate_code.py [base-ref]", file=sys.stderr)
        return 2

    groups = find_groups(REPO_ROOT)
    scope = ""
    if len(sys.argv) == 2:
        scope = " that gained copies in this change"
        if groups:
            groups = new_groups(groups, find_groups_at_ref(git_merge_base(REPO_ROOT, sys.argv[1], "HEAD")))

    if not groups:
        print(f"OK: no frontend code in {MIN_OCCURRENCES}+ places{scope}.")
        return 0

    print(f"ERROR: {len(groups)} group(s) of frontend code in {MIN_OCCURRENCES}+ places{scope}:\n")
    print(format_groups(groups))
    print(
        "\nExtract the shared block into a helper, fixture, or component. To keep a copy on purpose, wrap it\n"
        "in '// jscpd:ignore-start - <reason>' / '// jscpd:ignore-end' (between JSX elements: '{/* ... */}')."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
