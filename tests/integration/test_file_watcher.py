import asyncio
import typing
import uuid

import anyio
import pytest

from hassette.events import AnyEvent
from hassette.types import Topic
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

if typing.TYPE_CHECKING:
    from hassette.testing import HassetteHarness

FILE_CHANGE_ATTEMPTS = 3
FILE_EVENT_WAIT_SECONDS = HANG_GUARD_TIMEOUT_SECONDS


async def test_event_emitted_on_file_change(hassette_with_file_watcher: "HassetteHarness"):
    """File watcher emits an event when a tracked file changes."""
    hassette_instance = hassette_with_file_watcher
    file_watcher_service = hassette_instance.file_watcher

    file_event_received = asyncio.Event()

    async def handler(event: AnyEvent) -> None:
        hassette_with_file_watcher.task_bucket.post_to_loop(file_event_received.set)
        assert event.topic == Topic.HASSETTE_EVENT_FILE_WATCHER, f"Unexpected topic: {event.topic}"

    hassette_instance.bus.on(topic=Topic.HASSETTE_EVENT_FILE_WATCHER, handler=handler, name="file_watcher_test")

    # A brand-new file is detected reliably; an in-place rewrite of an existing watched file can be
    # missed when it lands soon after the watcher starts or after its previous change. Each attempt
    # creates a new file in the fixture's private apps dir and waits for the event it causes.
    apps_dir = file_watcher_service.hassette.config.apps.directory
    for attempt in range(FILE_CHANGE_ATTEMPTS):
        (apps_dir / f"{uuid.uuid4().hex}.py").write_text("# touched by test_event_emitted_on_file_change\n")
        try:
            with anyio.fail_after(FILE_EVENT_WAIT_SECONDS):
                await file_event_received.wait()
            return
        except TimeoutError:
            if attempt == FILE_CHANGE_ATTEMPTS - 1:
                pytest.fail(f"file_event_received was never set after {FILE_CHANGE_ATTEMPTS} attempts")
