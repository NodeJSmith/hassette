from hassette.models.helpers import UpdateInputBooleanParams
from hassette.testing import AppTestHarness

from my_apps.vacation_mode import VacationModeApp


async def test_changes_the_helper_the_app_created():
    async with AppTestHarness(
        VacationModeApp, config={"instance_name": "vacation_mode_app"}
    ) as harness:
        await harness.api.helpers.update(
            "vacation_mode", UpdateInputBooleanParams(icon="mdi:beach")
        )
        records = await harness.api.helpers.list("input_boolean")
        assert records[0].icon == "mdi:beach"
