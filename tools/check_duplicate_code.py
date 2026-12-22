#!/usr/bin/env python3
"""CI guard: flag TypeScript copied into 3+ places in ``frontend/src``, in one file or across many.

Python is covered by house-lint's HSL104 (see ``[tool.house-lint]`` in pyproject.toml), which only
reads Python. This is its frontend half: the same detector (jscpd, installed by the
``house-lint[duplicates]`` extra, which also pins its version) and the same grouping. The
``gates:duplicates`` mise task runs both.

Two copies are often parallel structure on purpose; a third usually means the block should have
been extracted. Imports never count, since no helper can remove a repeated import.

To keep copies on purpose, wrap each one you're adding in jscpd's own markers, and say why:

    // jscpd:ignore-start - <reason>
    ...block...
    // jscpd:ignore-end

A wrapped copy isn't counted, so the block passes once fewer than three copies are left unwrapped.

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
from dataclasses import dataclass
from pathlib import Path

from house_lint.jscpd import ClonePair, Fragment
from house_lint.rules.duplicate_code import clusters
from lint_helpers import REPO_ROOT, git_merge_base

SCAN_PATH = "frontend/src"

MIN_TOKENS = 40
MIN_LINES = 5
MIN_OCCURRENCES = 3
# How much of the shorter of two copies must also be in the other for them to be the same block,
# before and after an edit.
SAME_BLOCK_LINE_SHARE = 0.5

IGNORE_GLOBS = ["**/generated-types.ts", "**/ws-types.ts", "**/*.d.ts", "**/*.generated.ts"]
# Skips import statements. jscpd splits this option on commas, so the pattern can't contain one.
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
    """Return every clone pair jscpd finds in ``root``'s frontend, with absolute paths."""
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
    """Return each block with at least ``MIN_OCCURRENCES`` copies, as its sorted copies."""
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
    """Return the head groups that no base group accounts for.

    A base group accounts for a head group when it had at least as many copies of the same block.
    Paths play no part, so moving code passes. "The same block" allows for edits, because changing
    a line in one copy splits the match, and changing it in every copy leaves none of the old text
    intact, and neither adds a copy.
    """
    return [group for group in head if not any(accounts_for(old, group) for old in base)]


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
    added = "in total"
    if len(sys.argv) == 2:
        added = "added by this change"
        if groups:
            groups = new_groups(groups, find_groups_at_ref(git_merge_base(REPO_ROOT, sys.argv[1], "HEAD")))

    if not groups:
        print(f"OK: no frontend code copied into {MIN_OCCURRENCES}+ places {added}.")
        return 0

    print(f"ERROR: {len(groups)} block(s) of frontend code copied into {MIN_OCCURRENCES}+ places {added}:\n")
    print(format_groups(groups))
    print(
        "\nExtract the shared block into a helper, fixture, or component. To keep a copy on purpose, wrap it\n"
        "in '// jscpd:ignore-start - <reason>' / '// jscpd:ignore-end'."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
