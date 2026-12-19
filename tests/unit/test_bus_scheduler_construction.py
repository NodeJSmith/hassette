"""Building a ``Bus`` or ``Scheduler`` leaves the shared services untouched (#4875).

Each listener and job carries its own removal callback, set when it is registered, so a ``Bus`` or
``Scheduler`` that is built and thrown away (never initialized, never shut down) leaves nothing behind.
"""

from hassette.bus.bus import Bus
from hassette.scheduler.scheduler import Scheduler
from tests.support.factories import make_mock_parent
from tests.support.mock_hassette import make_mock_hassette


async def test_constructing_bus_and_scheduler_writes_nothing_to_their_services() -> None:
    hassette = make_mock_hassette()
    owner = make_mock_parent()

    Bus(hassette, parent=owner)
    Scheduler(hassette, parent=owner)

    assert hassette.bus_service.mock_calls == []
    assert hassette.scheduler_service.mock_calls == []
