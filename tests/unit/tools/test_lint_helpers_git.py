"""Characterization test for git_merge_base in lint_helpers.py.

The duplicate-code gate, check_duplicate_code.py, depends on comparing against the merge-base, not the
branch tip.
"""

from lint_helpers import git_merge_base

from .conftest import GitRepo


def test_merge_base_is_the_common_ancestor_not_base_tip(git_repo: GitRepo) -> None:
    git_repo.write("a.py", "1\n")
    root = git_repo.commit("root")

    git_repo.write("a.py", "1\n2\n")
    branch_point = git_repo.commit("branch point")

    git_repo.write("a.py", "1\n2\n3\n")
    head = git_repo.commit("pr commit")

    # Simulate main moving on, unrelated to the PR, after the branch point.
    later_main = git_repo.diverge("b.py", "unrelated\n", "unrelated main commit", branch_point)

    assert git_merge_base(git_repo.root, later_main, head) == branch_point
    assert git_merge_base(git_repo.root, later_main, head) != root
