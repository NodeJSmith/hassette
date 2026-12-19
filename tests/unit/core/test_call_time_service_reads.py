"""Building the service tree reads no service off the root and allocates no event streams (spec 178).

D1: the root opens the event streams as the first step of running, and a second open raises.
D2: a send before the streams open is dropped like one after they close.
D3: ``CommandExecutor`` and ``ApiWriteRecorder`` build their repository from the root on each access.
"""

from collections.abc import Callable
from unittest.mock import Mock

import pytest

from hassette.api.api import Api
from hassette.bus.bus import Bus
from hassette.config.config import HassetteConfig
from hassette.core.api_write_recorder import ApiWriteRecorder
from hassette.core.command_executor import CommandExecutor
from hassette.core.core import Hassette
from hassette.core.event_stream_service import ChannelState, EventStreamService
from hassette.core.telemetry.repository import TelemetryRepository
from hassette.scheduler.scheduler import Scheduler
from tests.support.factories import make_hassette_event
from tests.support.helpers import cleanup_hassette_streams


class TestBuildingReadsNoService:
    @pytest.mark.parametrize("resource_cls", [Api, Bus, Scheduler, CommandExecutor])
    def test_resource_builds_on_an_unwired_root(self, test_config: HassetteConfig, resource_cls: type) -> None:
        """Every service slot is unwired, so reading one at construction would raise."""
        hassette = Hassette(test_config)
        resource_cls(hassette, parent=hassette)

    def test_api_write_recorder_builds_on_an_unwired_root(self, test_config: HassetteConfig) -> None:
        ApiWriteRecorder(Hassette(test_config))

    async def test_wiring_allocates_no_streams(self, test_config: HassetteConfig) -> None:
        hassette = Hassette(test_config)
        hassette.wire_services()
        stream_service = hassette.event_stream_service
        assert stream_service._streams is None
        assert stream_service.channel_state is ChannelState.UNOPENED
        assert hassette.event_streams_closed is False


class TestOpeningStreams:
    async def test_second_open_raises(self, test_config: HassetteConfig) -> None:
        """The channel is single-use: a second open would replace the pair a bus may be draining."""
        hassette = Hassette(test_config)
        hassette.wire_services()
        hassette.event_stream_service.open_streams()
        try:
            with pytest.raises(RuntimeError, match="already opened"):
                hassette.event_stream_service.open_streams()
        finally:
            await cleanup_hassette_streams(hassette)

    def test_receive_stream_raises_while_unopened(self, test_config: HassetteConfig) -> None:
        service = EventStreamService(Hassette(test_config))
        with pytest.raises(RuntimeError, match="not open"):
            _ = service.receive_stream

    async def test_close_is_a_noop_while_unopened(self, test_config: HassetteConfig) -> None:
        service = EventStreamService(Hassette(test_config))
        await service.close_streams()
        assert service.channel_state is ChannelState.UNOPENED

    async def test_open_then_close_reads_closed(self, test_config: HassetteConfig) -> None:
        service = EventStreamService(Hassette(test_config))
        service.open_streams()
        assert service.channel_state is ChannelState.OPEN
        await service.close_streams()
        assert service.channel_state is ChannelState.CLOSED

    async def test_run_forever_opens_streams_before_reading_any_service(self, test_config: HassetteConfig) -> None:
        """A failure reading the executor, ``run_forever()``'s first service read, finds the streams already open."""
        hassette = Hassette(test_config)
        hassette.wire_services()
        hassette._command_executor = None  # the read right after the open raises
        try:
            with pytest.raises(RuntimeError, match="CommandExecutor"):
                await hassette.run_forever()
            assert hassette.event_stream_service.channel_state is ChannelState.OPEN
        finally:
            await cleanup_hassette_streams(hassette)


class TestSendBeforeOpen:
    async def test_send_before_open_is_dropped(self, test_config: HassetteConfig) -> None:
        """Dropped like a send after the close: forwarding it to the unopened service would raise."""
        hassette = Hassette(test_config)
        hassette.wire_services()

        await hassette.send_event(make_hassette_event())

        assert hassette.event_stream_service.channel_state is ChannelState.UNOPENED


def build_command_executor(hassette: Hassette) -> CommandExecutor:
    return CommandExecutor(hassette, parent=hassette)


class TestRepositoryReadAtCallTime:
    @pytest.mark.parametrize("build_owner", [build_command_executor, ApiWriteRecorder])
    def test_each_access_reads_the_roots_current_database_service(
        self,
        test_config: HassetteConfig,
        monkeypatch: pytest.MonkeyPatch,
        build_owner: Callable[[Hassette], CommandExecutor | ApiWriteRecorder],
    ) -> None:
        hassette = Hassette(test_config)
        owner = build_owner(hassette)

        first_db, second_db = Mock(), Mock()
        # The root's read-only database_service accessor reads this slot, so swapping the slot swaps the service.
        monkeypatch.setattr(hassette, "_database_service", first_db)
        first = owner.repository
        monkeypatch.setattr(hassette, "_database_service", second_db)
        second = owner.repository

        assert isinstance(first, TelemetryRepository)
        assert first is not second
        assert first._db_service is first_db
        assert second._db_service is second_db
