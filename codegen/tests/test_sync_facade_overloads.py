"""Tests that the sync facade generator carries ``@overload`` stubs onto the facade."""

import ast
from pathlib import Path

import pytest

from hassette_codegen.sync_facade.generic import generate_sync_helpers

SOURCE = '''
class HelperClient:
    @overload
    async def fetch(self, kind: Literal["a"]) -> ARecord: ...
    @overload
    async def fetch(self, kind: Literal["b"], *, limit: int = 5) -> list[BRecord]: ...

    async def fetch(self, kind: str, *, limit: int = 5) -> Any:
        """Fetch records."""

    @typing.overload
    def send(self, wait: Literal[False] = False) -> Coroutine[Any, Any, None]: ...
    @typing.overload
    def send(self, wait: Literal[True]) -> "Coroutine[Any, Any, ARecord]": ...

    def send(self, wait: bool = False) -> Coroutine[Any, Any, ARecord | None]:
        """Send it."""

    async def plain(self) -> int:
        """Not overloaded."""

    @overload
    async def _private(self, x: int) -> int: ...
    @overload
    async def _private(self, x: str) -> str: ...

    async def _private(self, x: int | str) -> int | str:
        """Not on the facade."""
'''


@pytest.fixture
def facade_methods(tmp_path: Path) -> list[ast.FunctionDef]:
    """The public methods generated for ``SOURCE``, in emitted order."""
    source_path = tmp_path / "helpers.py"
    source_path.write_text(SOURCE, encoding="utf-8")
    module = ast.parse(generate_sync_helpers(source_path))
    facade = next(node for node in module.body if isinstance(node, ast.ClassDef))
    return [
        node for node in facade.body if isinstance(node, ast.FunctionDef) and node.name in {"fetch", "send", "plain"}
    ]


def test_overload_stubs_are_emitted_desynced_before_their_implementation(facade_methods: list[ast.FunctionDef]) -> None:
    """Each stub becomes a sync ``@overload def`` returning the awaited type, directly before its wrapper."""
    # Unparsed source starts with one line per decorator, then the ``def`` line.
    signatures = [ast.unparse(node).splitlines()[: len(node.decorator_list) + 1] for node in facade_methods]

    assert signatures == [
        ["@overload", "def fetch(self, kind: Literal['a']) -> ARecord:"],
        ["@overload", "def fetch(self, kind: Literal['b'], *, limit: int=5) -> list[BRecord]:"],
        ["def fetch(self, kind: str, *, limit: int=5) -> Any:"],
        ["@overload", "def send(self, wait: Literal[False]=False) -> None:"],
        ["@overload", "def send(self, wait: Literal[True]) -> ARecord:"],
        ["def send(self, wait: bool=False) -> ARecord | None:"],
        ["def plain(self) -> int:"],
    ]


def test_private_overloads_stay_off_the_facade(tmp_path: Path) -> None:
    """Stubs for a method the facade doesn't wrap are dropped along with it."""
    source_path = tmp_path / "helpers.py"
    source_path.write_text(SOURCE, encoding="utf-8")

    assert "_private" not in generate_sync_helpers(source_path)
