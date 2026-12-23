"""Characterization tests for tools/check_test_factories.py.

Pin which local factory definitions the guard flags as shadowing a shared
factory, and which it leaves alone (no registry match, or exempted via
'# factory-local:').
"""

from collections.abc import Callable
from pathlib import Path

import check_test_factories
import pytest
from check_test_factories import check_file, iter_paths

# Each case: (id, source, line of the flagged def, its name, the shared factory's module).
FLAGGED_CASES: list[tuple[str, str, int, str, str]] = [
    (
        "local_factory_shadows_shared_flagged",
        """\
        def make_mock_event():
            return None
        """,
        1,
        "make_mock_event",
        "tests.support.factories",
    ),
    (
        "empty_annotation_does_not_exempt",
        """\
        def make_mock_event():  # factory-local:
            return None
        """,
        1,
        "make_mock_event",
        "tests.support.factories",
    ),
    (
        "async_def_flagged",
        """\
        async def noop():
            pass
        """,
        1,
        "noop",
        "tests.support.helpers",
    ),
    # A def inside an if/try/with block is still bound at module level, and just as importable.
    (
        "conditional_def_shadow_flagged",
        """\
        if True:
            def make_execution_record():
                return None
        """,
        2,
        "make_execution_record",
        "tests.support.factories",
    ),
    # Unlike the lazy-import guard, this one only checks the def's own line.
    (
        "annotation_must_be_on_def_line_not_preceding_comment",
        """\
        # factory-local: not on the def line
        def make_mock_event():
            return None
        """,
        2,
        "make_mock_event",
        "tests.support.factories",
    ),
]


# Each case: (id, source).
NOT_FLAGGED_CASES: list[tuple[str, str]] = [
    (
        "local_factory_no_shared_counterpart_not_flagged",
        """\
        def make_special_widget():
            return None
        """,
    ),
    (
        "exempted_local_factory_not_flagged",
        """\
        def make_mock_event():  # factory-local: returns SimpleNamespace
            return None
        """,
    ),
    (
        "async_def_exempted_not_flagged",
        """\
        async def noop():  # factory-local: sync-facade helper needs a real coroutine
            pass
        """,
    ),
    # A class method sharing a registry name is not a top-level shadow -- it isn't importable as a
    # drop-in replacement for the shared factory, so it carries none of the duplication risk.
    (
        "class_method_shadow_not_flagged",
        """\
        class Helper:
            def make_manifest(self):
                return None
        """,
    ),
    # A closure is scoped to its enclosing call, not a module-level duplicate of the shared factory.
    (
        "nested_function_shadow_not_flagged",
        """\
        def outer():
            def noop():
                pass
            return noop
        """,
    ),
]


def shadow_message(name: str, module: str) -> str:
    """The violation message for a local `name` that shadows the shared factory in `module`."""
    return f"Local '{name}()' shadows shared factory — use 'from {module} import {name}'"


@pytest.mark.parametrize(
    ("source", "lineno", "name", "module"), [c[1:] for c in FLAGGED_CASES], ids=[c[0] for c in FLAGGED_CASES]
)
def test_shadow_flagged(write_sample: Callable[[str], Path], source: str, lineno: int, name: str, module: str) -> None:
    assert check_file(write_sample(source)) == [(lineno, shadow_message(name, module))]


@pytest.mark.parametrize("source", [c[1] for c in NOT_FLAGGED_CASES], ids=[c[0] for c in NOT_FLAGGED_CASES])
def test_shadow_not_flagged(write_sample: Callable[[str], Path], source: str) -> None:
    assert check_file(write_sample(source)) == []


def test_canonical_definition_not_flagged_as_self_shadow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A factory def written to the file SHARED_FACTORIES names as its own canonical module is
    not flagged as shadowing itself. Uses a fabricated repo root (monkeypatched REPO_ROOT)
    rather than tmp_path directly, since ``_dotted_module_path`` returns None -- and every def
    is treated as a shadow candidate -- for paths outside REPO_ROOT.
    """
    monkeypatch.setattr(check_test_factories, "REPO_ROOT", tmp_path)
    canonical = tmp_path / "tests" / "support" / "factories.py"
    canonical.parent.mkdir(parents=True)
    canonical.write_text("def make_scheduled_job():\n    return None\n")

    assert check_file(canonical) == []


def test_same_name_in_different_file_still_flagged_as_shadow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same factory name defined outside its canonical module is still a shadow, even
    though both files resolve under the same fabricated REPO_ROOT -- self-exemption only
    suppresses the canonical module's own definition, not any file sharing the def name.
    """
    monkeypatch.setattr(check_test_factories, "REPO_ROOT", tmp_path)
    other = tmp_path / "tests" / "unit" / "test_something.py"
    other.parent.mkdir(parents=True)
    other.write_text("def make_scheduled_job():\n    return None\n")

    assert check_file(other) == [(1, shadow_message("make_scheduled_job", "tests.support.factories"))]


@pytest.mark.parametrize("path", iter_paths(), ids=lambda p: str(p))
def test_real_repo_files_pass(path: Path) -> None:
    """The guard must stay green on the actual repo files it polices."""
    assert check_file(path) == []


def test_shared_factories_registry_is_fresh() -> None:
    """Every SHARED_FACTORIES entry must resolve to a real module attribute.

    SHARED_FACTORIES is hand-maintained -- nothing else verifies it stays in sync with
    tests/support/. A stale entry (a factory moved, this dict wasn't updated) would keep
    flagging duplicates correctly while suggesting a broken import; this test fails fast
    instead of letting that ship silently.
    """
    assert check_test_factories.check_shared_factories_freshness() == []


def test_shared_factories_freshness_catches_stale_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A registry entry naming a real module but a nonexistent attribute is reported."""
    monkeypatch.setitem(check_test_factories.SHARED_FACTORIES, "make_totally_fake_factory", "tests.support.factories")

    stale = check_test_factories.check_shared_factories_freshness()

    assert stale == ["'make_totally_fake_factory': not found in 'tests.support.factories'"]
