"""Asking for usernames and passwords at a terminal (src/hassette/cli/prompts.py)."""

import getpass
import io
import json
import sys
from collections.abc import Callable, Iterator

import pytest
from hassette_wire import MAX_PASSWORD_LENGTH, MAX_USERNAME_LENGTH

from hassette.cli.prompts import ask_new_password, ask_password, ask_secret, ask_username


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Set what is typed at a terminal, in order; running out is Ctrl-D."""

    def type_in(*typed: str) -> None:
        remaining: Iterator[str] = iter(typed)

        def answer(_prompt: str = "") -> str:
            try:
                return next(remaining)
            except StopIteration:
                raise EOFError from None

        monkeypatch.setattr(sys, "stdin", Terminal())
        monkeypatch.setattr("builtins.input", answer)
        monkeypatch.setattr(getpass, "getpass", answer)

    return type_in


def refusal(ask: Callable[[], str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit):
        ask()
    return json.loads(capsys.readouterr().out)["detail"]


def test_username_is_asked_for_and_trimmed(answers) -> None:
    answers("  jess ")
    assert ask_username(None, json_mode=True) == "jess"


@pytest.mark.parametrize(
    ("typed", "detail"), [("  ", "can't be empty"), ("x" * (MAX_USERNAME_LENGTH + 1), f"over {MAX_USERNAME_LENGTH}")]
)
def test_unusable_username_is_refused(answers, capsys, typed: str, detail: str) -> None:
    answers(typed)
    assert detail in refusal(lambda: ask_username(None, json_mode=True), capsys)


def test_empty_secret_is_refused(answers, capsys) -> None:
    answers("")
    assert "The api token can't be empty" in refusal(lambda: ask_secret("API token", json_mode=True), capsys)


def test_a_closed_prompt_is_a_usage_error(answers, capsys) -> None:
    answers()
    assert "Nothing was entered" in refusal(lambda: ask_password(json_mode=True), capsys)


@pytest.mark.parametrize("ask", [ask_password, ask_new_password])
def test_overlong_password_is_refused(answers, capsys, ask: Callable[..., str]) -> None:
    answers("x" * (MAX_PASSWORD_LENGTH + 1))
    assert f"over {MAX_PASSWORD_LENGTH}" in refusal(lambda: ask(json_mode=True), capsys)


def test_new_password_is_typed_twice(answers, capsys) -> None:
    answers("long enough", "long enough")
    assert ask_new_password(json_mode=True) == "long enough"

    answers("long enough", "something else")
    assert "don't match" in refusal(lambda: ask_new_password(json_mode=True), capsys)
