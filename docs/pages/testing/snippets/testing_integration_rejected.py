import pytest

from hassette.integration import (
    CommandDispatchResult,
    IntegrationCommandRejectedError,
)
from hassette.testing import AppTestHarness

from my_apps.cat_feeder import CatFeederApp


async def test_undeclared_button_is_rejected():
    config = {"instance_name": "cat_feeder"}
    async with AppTestHarness(CatFeederApp, config=config) as harness:
        with pytest.raises(IntegrationCommandRejectedError) as exc_info:
            await harness.simulate_button_press("refill")

        assert exc_info.value.reason == CommandDispatchResult.NOT_DECLARED
