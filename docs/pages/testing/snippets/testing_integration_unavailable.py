from unittest.mock import AsyncMock, patch

from hassette.testing import AppTestHarness

from my_apps.speaker_volume import SpeakerVolumeApp


async def test_failed_poll_marks_volume_unavailable():
    config = {"instance_name": "speaker_volume"}
    async with AppTestHarness(SpeakerVolumeApp, config=config) as harness:
        with patch.object(
            harness.app,
            "read_speaker_volume",
            AsyncMock(side_effect=ConnectionError),
        ):
            await harness.app.poll()

        assert harness.app.volume.is_unavailable
