"""Unit tests for the sync facade generator's output normalization and docstring rewriting."""

from hassette_codegen.output import format_via_ruff
from hassette_codegen.sync_facade.ast_utils import desync_docstring


def test_check_mode_normalizes_through_ruff() -> None:
    """format_via_ruff produces byte-identical output for code differing only in whitespace."""
    # One version with extra blank lines and trailing whitespace
    content_messy = (
        "x = 1\n"
        "\n"
        "\n"
        "\n"
        "y = 2  \n"  # trailing whitespace
        "\n"
    )
    # The canonical form
    content_clean = "x = 1\n\n\ny = 2\n"

    normalized_messy = format_via_ruff(content_messy)
    normalized_clean = format_via_ruff(content_clean)

    assert normalized_messy == normalized_clean, (
        f"format_via_ruff did not normalize to identical output.\n"
        f"Messy → {normalized_messy!r}\n"
        f"Clean → {normalized_clean!r}"
    )


def test_desync_docstring_removes_inline_async_sentence() -> None:
    """An async/awaited sentence wrapped mid-paragraph is removed without joining long lines."""
    # Mirrors Bus.on(): the async sentence breaks across a line, so a naive collapse would
    # join "subscriptions." and "Registration" into a >120-char line.
    doc = (
        "This is the public registration method for raw topic subscriptions. This method is\n"
        "``async`` and must be awaited. Registration completes before the call returns —\n"
        "``sub.listener.db_id`` is a valid integer immediately on return."
    )
    result = desync_docstring(doc)

    assert "must be awaited" not in result
    assert "``async``" not in result
    assert "Registration completes before the call returns" in result
    max_body_width = 120 - 8  # line limit minus method-body indent
    assert all(len(line) <= max_body_width for line in result.splitlines()), result


def test_desync_docstring_preserves_summary_blank_line() -> None:
    """When the async sentence starts the body paragraph, the summary's blank line survives."""
    doc = (
        "Subscribe to state changes for a specific entity.\n"
        "\n"
        "This method is ``async`` and must be awaited. Registration completes before the call\n"
        "returns. ``sub.listener.db_id`` is a valid integer immediately on return."
    )
    result = desync_docstring(doc)

    assert "must be awaited" not in result
    # Summary line stays on its own, separated by a blank line from the body.
    assert result.startswith("Subscribe to state changes for a specific entity.\n\n")


def test_desync_docstring_rewrites_awaited_inline_phrase() -> None:
    """The scheduler's 'awaited inline' phrasing becomes 'completes inline'."""
    doc = "DB registration is awaited inline — ``job.db_id`` is set before this method returns."
    result = desync_docstring(doc)

    assert "awaited inline" not in result
    assert "DB registration completes inline" in result


def test_desync_docstring_leaves_async_free_docstrings_untouched() -> None:
    """A docstring with no async phrasing is returned unchanged (e.g. Api method docs)."""
    doc = "Get all entities in Home Assistant.\n\nReturns:\n    A list of states."
    assert desync_docstring(doc) == doc
