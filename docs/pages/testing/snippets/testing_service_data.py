from hassette import App, AppConfig
from hassette.testing import AppTestHarness


class MorningBriefing(App[AppConfig]):
    async def on_initialize(self) -> None:
        result = await self.api.call_service(
            "calendar",
            "get_events",
            target={"entity_id": "calendar.family"},
            return_response=True,
            duration={"hours": 24},
        )
        events = result.response["calendar.family"]["events"]
        for event in events:
            await self.api.notify(event["summary"], "phone")


async def test_sends_each_event():
    async with AppTestHarness(
        MorningBriefing,
        config={"instance_name": "morning_briefing"},
        start_app=False,
    ) as harness:
        harness.api.set_outcome(
            "call_service",
            {"calendar.family": {"events": [{"summary": "Dentist"}]}},
            domain="calendar",
            service="get_events",
        )
        await harness.start_app()

        harness.api.assert_called("notify", message="Dentist")
