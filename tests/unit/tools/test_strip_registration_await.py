"""Tests for tools/strip_registration_await.py, the codemod users run to drop ``await`` from registration calls."""

import ast
import textwrap
from pathlib import Path

import pytest
from strip_registration_await import main, strip_markdown, strip_source


def strip(source: str) -> tuple[str, int]:
    new, count = strip_source(textwrap.dedent(source))
    ast.parse(new)
    return new, count


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(
            'sub = await self.bus.on_state_change("light.x", handler=h, name="x")',
            'sub = self.bus.on_state_change("light.x", handler=h, name="x")',
            id="bus",
        ),
        pytest.param(
            'job = await self.scheduler.run_in(h, 5, name="x")',
            'job = self.scheduler.run_in(h, 5, name="x")',
            id="scheduler",
        ),
        pytest.param(
            'sub = await bus2.on(topic="t", handler=h, name="x")',
            'sub = bus2.on(topic="t", handler=h, name="x")',
            id="numbered-receiver",
        ),
        pytest.param(
            'await self.integration.add_sensor("k", name="x")',
            'self.integration.add_sensor("k", name="x")',
            id="integration",
        ),
        pytest.param(
            'sub = await (self.bus.on(topic="t", handler=h, name="x"))',
            'sub = (self.bus.on(topic="t", handler=h, name="x"))',
            id="parenthesized",
        ),
        pytest.param(
            'label = "café"; await self.bus.on(topic="t", handler=h, name="x")',
            'label = "café"; self.bus.on(topic="t", handler=h, name="x")',
            id="non-ascii-before-await",
        ),
    ],
)
def test_strips_registration_await(before: str, after: str) -> None:
    new, count = strip(f"async def f(self):\n    {before}\n")

    assert new == f"async def f(self):\n    {after}\n"
    assert count == 1


def test_line_continuation_after_await_still_parses() -> None:
    new, count = strip(
        """\
        async def f(self):
            sub = await \\
                self.bus.on(topic="t", handler=h, name="x")
        """
    )

    assert "await" not in new
    assert count == 1


@pytest.mark.parametrize(
    "line",
    [
        pytest.param('await self.api.call_service("light", "turn_on")', id="api-write"),
        pytest.param('await self.bus.wait_for("t", timeout=1)', id="wait_for"),
        pytest.param("await app.on_tick(event)", id="app-handler"),
        pytest.param('await self.bus.sync.on(topic="t", handler=h, name="x")', id="sync-facade"),
        pytest.param('await b.on(topic="t", handler=h, name="x")', id="aliased-receiver"),
        pytest.param('await self.omnibus.run_in(h, 5, name="x")', id="receiver-word-not-a-bus"),
        pytest.param("await self.busy_client.on_message()", id="receiver-word-starts-with-bus"),
        pytest.param("await self.scheduler.on_initialize()", id="lifecycle-hook"),
    ],
)
def test_leaves_other_awaits(line: str) -> None:
    source = f"async def f(self):\n    {line}\n"

    assert strip(source) == (source, 0)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (
            "app.bus.on_state_change.assert_awaited_once_with(name='x')",
            "app.bus.on_state_change.assert_called_once_with(name='x')",
        ),
        ("app.scheduler.run_in.assert_not_awaited()", "app.scheduler.run_in.assert_not_called()"),
        ("app.bus.on.assert_any_await(name='x')", "app.bus.on.assert_any_call(name='x')"),
        ("n = app.scheduler.run_daily.await_count", "n = app.scheduler.run_daily.call_count"),
        ("calls = app.scheduler.run_cron.await_args_list", "calls = app.scheduler.run_cron.call_args_list"),
    ],
)
def test_renames_awaited_mock_assertions_on_registration_methods(before: str, after: str) -> None:
    assert strip(f"{before}\n") == (f"{after}\n", 1)


def test_leaves_awaited_mock_assertions_on_api_writes() -> None:
    source = "app.api.call_service.assert_awaited_once()\n"

    assert strip(source) == (source, 0)


def test_form_feed_does_not_shift_lines() -> None:
    new, count = strip('x = "a\x0cb"\nasync def f(self):\n    await self.bus.on(topic="t", handler=h, name="x")\n')

    assert count == 1
    assert "await" not in new


def test_unparseable_source_raises() -> None:
    with pytest.raises(SyntaxError):
        strip_source("await self.bus.on(\n")


def test_unparseable_file_is_reported_and_left_alone(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    broken = tmp_path / "broken.py"
    broken.write_text("await self.bus.on(\n")

    assert main([str(tmp_path)]) == 1

    assert broken.read_text() == "await self.bus.on(\n"
    assert f"{broken}: skipped, can't parse it" in capsys.readouterr().err


def test_unparseable_markdown_block_is_left_alone() -> None:
    broken = "```python\nawait self.bus.on(\n```\n"
    text = broken + '\n```python\nsub = await self.bus.on(topic="t", handler=h, name="x")\n```\n'

    new, count = strip_markdown(text)

    assert new == text.replace("sub = await ", "sub = ")
    assert count == 1


def test_markdown_dedent_keeps_blank_lines_inside_an_indented_block() -> None:
    text = (
        '!!! note\n\n    ```python\n    a = 1\n\n    sub = await self.bus.on(topic="t", handler=h, name="x")\n    ```\n'
    )

    new, count = strip_markdown(text)

    assert new == text.replace("sub = await ", "sub = ")
    assert count == 1


def test_markdown_fragment_with_top_level_await() -> None:
    text = 'Intro.\n\n```python\nsub = await self.bus.on(topic="t", handler=h, name="x")\n```\n'

    new, count = strip_markdown(text)

    assert new == 'Intro.\n\n```python\nsub = self.bus.on(topic="t", handler=h, name="x")\n```\n'
    assert count == 1


def test_markdown_block_indented_under_an_admonition() -> None:
    text = '!!! note\n\n    ```python\n    sub = await self.bus.on(topic="t", handler=h, name="x")\n    ```\n'

    new, count = strip_markdown(text)

    assert new == '!!! note\n\n    ```python\n    sub = self.bus.on(topic="t", handler=h, name="x")\n    ```\n'
    assert count == 1


def test_markdown_pycon_block_is_left_alone() -> None:
    text = '```pycon\n>>> await self.bus.on(topic="t", handler=h, name="x")\n```\n'

    assert strip_markdown(text) == (text, 0)


def test_files_keep_crlf_endings_and_non_utf8_files_are_skipped(tmp_path: Path) -> None:
    crlf = tmp_path / "crlf.py"
    crlf.write_bytes(b'async def f(self):\r\n    await self.bus.on(topic="t", handler=h, name="\xc3\xa9")\r\n')
    latin1 = tmp_path / "latin1.py"
    latin1_bytes = b'# \xe9\nasync def f(self):\n    await self.bus.on(topic="t", handler=h, name="x")\n'
    latin1.write_bytes(latin1_bytes)

    assert main([str(tmp_path)]) == 0

    assert crlf.read_bytes() == b'async def f(self):\r\n    self.bus.on(topic="t", handler=h, name="\xc3\xa9")\r\n'
    assert latin1.read_bytes() == latin1_bytes


def test_directory_walk_skips_virtualenvs_and_hidden_dirs(tmp_path: Path) -> None:
    source = 'async def f(self):\n    await self.bus.on(topic="t", handler=h, name="x")\n'
    app = tmp_path / "apps" / "app.py"
    skipped = [
        tmp_path / ".venv" / "lib" / "dep.py",
        tmp_path / "node_modules" / "x.py",
        tmp_path / "site-packages" / "y.py",
    ]
    for path in [app, *skipped]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    assert main([str(tmp_path)]) == 0

    assert "await" not in app.read_text()
    for path in skipped:
        assert path.read_text() == source


def test_missing_path_exits_before_rewriting_anything(tmp_path: Path) -> None:
    source = 'async def f(self):\n    await self.bus.on(topic="t", handler=h, name="x")\n'
    app = tmp_path / "app.py"
    app.write_text(source)

    with pytest.raises(SystemExit) as exc_info:
        main([str(app), str(tmp_path / "missing")])

    assert exc_info.value.code == 2
    assert app.read_text() == source


def test_no_paths_exits_with_usage() -> None:
    with pytest.raises(SystemExit) as exc_info:
        main([])

    assert exc_info.value.code == 2
