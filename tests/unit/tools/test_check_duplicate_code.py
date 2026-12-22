"""Tests for tools/check_duplicate_code.py, run against the real jscpd on throwaway git repos."""

import sys

import check_duplicate_code
import pytest

from .conftest import GitRepo

BLOCK = """\
export function summarize(items: string[], limit: number): string[] {
  const out: string[] = [];
  for (const item of items) {
    if (item.length > limit) {
      out.push(item.toUpperCase());
    } else {
      out.push(item.toLowerCase());
    }
  }
  return out.filter((value) => value !== "").map((value) => value.trim());
}
"""
# Differences from BLOCK spread out, so no shared run is long enough for jscpd to match the two.
LOOKALIKE_BLOCK = (
    BLOCK.replace("summarize", "shorten").replace("item.length > limit", "limit < 3").replace("toLowerCase", "trim")
)
OTHER_BLOCK = """\
export class Counter {
  private total = 0;
  private readonly seen = new Map<string, number>();
  add(key: string, amount = 1): this {
    this.total += amount;
    this.seen.set(key, (this.seen.get(key) ?? 0) + amount);
    return this;
  }
  get average(): number {
    return this.seen.size === 0 ? 0 : this.total / this.seen.size;
  }
}
"""
IMPORTS = """\
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { getSystemStatus, getTelemetryStatus } from "../api/endpoints";
import { useAppStore } from "../state/store";
import {
  advanceTime,
  useFakeTimersForEachTest,
  waitForCallCount,
} from "../test/query-test-utils";
"""


@pytest.fixture
def gate(git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch):
    """Return a callable that runs the gate in ``git_repo``, against ``base`` when one is given."""
    monkeypatch.setattr(check_duplicate_code, "REPO_ROOT", git_repo.root)

    def run(base: str | None = None) -> int:
        monkeypatch.setattr(sys, "argv", ["check_duplicate_code.py", *([base] if base else [])])
        return check_duplicate_code.main()

    return run


def write_copies(git_repo: GitRepo, *names: str, block: str = BLOCK) -> None:
    for name in names:
        git_repo.write(f"frontend/src/{name}", block)


def test_a_third_copy_fails_and_a_second_passes(git_repo: GitRepo, gate) -> None:
    write_copies(git_repo, "a.ts")
    base = git_repo.commit("one copy")

    write_copies(git_repo, "b.ts")
    git_repo.commit("second copy")
    assert gate(base) == 0

    write_copies(git_repo, "c.ts")
    git_repo.commit("third copy")
    assert gate(base) == 1


def test_a_tsx_copy_counts_with_ts_copies(git_repo: GitRepo, gate) -> None:
    write_copies(git_repo, "a.ts", "b.tsx")
    base = git_repo.commit("two copies")

    write_copies(git_repo, "c.tsx")
    git_repo.commit("third copy")
    assert gate(base) == 1


def test_a_fourth_copy_of_an_old_group_fails(git_repo: GitRepo, gate) -> None:
    write_copies(git_repo, "a.ts", "b.ts", "c.ts")
    base = git_repo.commit("old group")

    write_copies(git_repo, "d.ts")
    git_repo.commit("fourth copy")
    assert gate(base) == 1


def test_an_unrelated_new_group_is_not_excused_by_an_old_one(git_repo: GitRepo, gate) -> None:
    write_copies(git_repo, "a.ts", "b.ts", "c.ts")
    base = git_repo.commit("old group")

    write_copies(git_repo, "d.ts", "e.ts", "f.ts", block=OTHER_BLOCK)
    git_repo.commit("new group")
    assert gate(base) == 1


def test_a_third_copy_is_not_excused_by_a_lookalike_old_group(git_repo: GitRepo, gate) -> None:
    write_copies(git_repo, "a.ts", "b.ts", "c.ts")
    write_copies(git_repo, "d.ts", "e.ts", block=LOOKALIKE_BLOCK)
    base = git_repo.commit("old group, and two copies that share most of its lines")
    assert [len(group) for group in check_duplicate_code.find_groups(git_repo.root)] == [3]

    write_copies(git_repo, "f.ts", block=LOOKALIKE_BLOCK)
    git_repo.commit("third copy of the lookalike")
    assert gate(base) == 1


def test_moving_copies_passes(git_repo: GitRepo, gate) -> None:
    git_repo.write("frontend/src/all.ts", f"{BLOCK}\n{OTHER_BLOCK}")
    write_copies(git_repo, "b.ts", "c.ts")
    base = git_repo.commit("old group")

    # Not a rename: the block leaves a file that stays for one that is new.
    git_repo.write("frontend/src/all.ts", OTHER_BLOCK)
    write_copies(git_repo, "moved/a.ts")
    git_repo.commit("move one copy out")
    assert gate(base) == 0


@pytest.mark.parametrize("edited", [("a.ts",), ("a.ts", "b.ts", "c.ts")], ids=["one-copy", "every-copy"])
def test_editing_old_copies_passes(git_repo: GitRepo, gate, edited: tuple[str, ...]) -> None:
    # Two blocks long, so what an edit in the middle leaves on either side is still a match.
    old = f"{BLOCK}\n{OTHER_BLOCK}"
    write_copies(git_repo, "a.ts", "b.ts", "c.ts", block=old)
    base = git_repo.commit("old group")

    write_copies(git_repo, *edited, block=old.replace("private total = 0;", "private total = 1 + 2;"))
    git_repo.commit("edit")
    assert gate() == 1, "the edit must leave a group behind, or this proves nothing"
    assert gate(base) == 0


def test_splitting_an_old_group_by_editing_half_its_copies_passes(git_repo: GitRepo, gate) -> None:
    write_copies(git_repo, "a.ts", "b.ts", "c.ts", "d.ts", "e.ts", "f.ts")
    base = git_repo.commit("old group of six")

    write_copies(git_repo, "d.ts", "e.ts", "f.ts", block=LOOKALIKE_BLOCK)
    git_repo.commit("edit three copies the same way")
    assert [len(group) for group in check_duplicate_code.find_groups(git_repo.root)] == [3, 3]
    assert gate(base) == 0


def test_a_wrapped_copy_is_not_counted(git_repo: GitRepo, gate) -> None:
    write_copies(git_repo, "a.ts", "b.ts")
    base = git_repo.commit("two copies")

    write_copies(git_repo, "c.ts", block=f"// jscpd:ignore-start - on purpose\n{BLOCK}// jscpd:ignore-end\n")
    git_repo.commit("wrapped third copy")
    assert gate(base) == 0


def test_repeated_imports_do_not_count(git_repo: GitRepo, gate) -> None:
    write_copies(git_repo, "a.test.ts", "b.test.ts", "c.test.ts", block=IMPORTS)
    git_repo.write("frontend/src/code.ts", BLOCK)
    git_repo.commit("shared imports")
    assert gate() == 0


def test_generated_files_do_not_count(git_repo: GitRepo, gate) -> None:
    write_copies(git_repo, "a.ts", "b.ts", "api/generated-types.ts")
    git_repo.commit("two copies and a generated one")
    assert gate() == 0


def test_compares_with_the_merge_base_not_the_base_tip(git_repo: GitRepo, gate) -> None:
    write_copies(git_repo, "a.ts", "b.ts", "c.ts")
    branch_point = git_repo.commit("old group")
    git_repo.write("README.md", "changed\n")
    git_repo.commit("pr commit")

    # The base branch removes the duplication after this branch started. That isn't this branch's doing.
    base_tip = git_repo.diverge("frontend/src/c.ts", OTHER_BLOCK, "remove a copy", branch_point)
    assert gate(base_tip) == 0


def test_a_scan_that_matches_no_files_is_an_error(git_repo: GitRepo, gate) -> None:
    git_repo.write("frontend/src/styles.css", "a { color: red; }\n")
    git_repo.commit("no typescript")
    with pytest.raises(RuntimeError, match="jscpd failed"):
        gate()
