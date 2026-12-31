from hassette.models.helpers import InputBooleanRecord
from hassette.testing import AppTestHarness

from my_apps.vacation_mode import VacationModeApp


async def test_app_creates_vacation_mode_helper():
    async with AppTestHarness(
        VacationModeApp, config={"instance_name": "vacation_mode_app"}
    ) as harness:
        records = await harness.api.helpers.list("input_boolean")
        assert len(records) == 1
        assert records[0].id == "vacation_mode"
        assert records[0].name == "vacation_mode"
        assert records[0].initial is False


async def test_list_returns_seeded_helper():
    async with AppTestHarness(
        VacationModeApp, config={"instance_name": "vacation_mode_app"}
    ) as harness:
        harness.seed_helper(
            InputBooleanRecord(id="guest_mode", name="Guest Mode", initial=False)
        )
        records = await harness.api.helpers.list("input_boolean")
        assert len(records) == 2
        assert "guest_mode" in {r.id for r in records}
