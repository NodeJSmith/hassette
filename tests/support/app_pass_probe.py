"""What app files written by the app-pass tests share with the test that wrote them.

An app imported from a temp directory can't close over a test's objects, so its source imports this module instead.
"""

import asyncio
from collections import defaultdict

GATES: "defaultdict[str, asyncio.Event]" = defaultdict(asyncio.Event)
"""Events an app waits on or sets, by a name the test picks."""

LOG: list[str] = []
"""What the apps did, in order."""

ERRORS: list[BaseException] = []
"""Exceptions an app caught for the test to check."""


def reset() -> None:
    """Forget everything an earlier test left here."""
    GATES.clear()
    LOG.clear()
    ERRORS.clear()
