from pathlib import Path

from hassette.integration import EntityState
from hassette.testing import AppTestHarness
from whenever import Instant

from my_apps.cat_feeder import CatFeederApp


# --8<-- [start:restore]
async def test_feeder_stays_paused_after_a_restart():
    async with AppTestHarness(
        CatFeederApp,
        config={"instance_name": "cat_feeder"},
        restored_entities={"paused": True},
    ) as harness:
        assert harness.app.paused.is_on
# --8<-- [end:restore]


# --8<-- [start:attributes]
async def test_last_feeding_keeps_its_attributes():
    fed_at = Instant.from_utc(2026, 1, 1, hour=7)
    last_fed = EntityState(fed_at, {"portion_grams": 40})
    async with AppTestHarness(
        CatFeederApp,
        config={"instance_name": "cat_feeder"},
        restored_entities={"last_fed": last_fed},
    ) as harness:
        assert harness.app.last_fed.value == fed_at
        assert harness.app.last_fed.attributes == {"portion_grams": 40}
# --8<-- [end:attributes]


# --8<-- [start:restart]
async def test_a_feeding_survives_a_restart(tmp_path: Path):
    config = {"instance_name": "cat_feeder"}
    async with AppTestHarness(
        CatFeederApp, config=config, tmp_path=tmp_path
    ) as first:
        await first.simulate_button_press("feed_now")
        fed_at = first.app.last_fed.value
        saved = {
            entity.declaration.key: entity.state
            for entity in first.integration_entities
        }

    async with AppTestHarness(
        CatFeederApp, config=config, tmp_path=tmp_path, restored_entities=saved
    ) as second:
        assert second.app.last_fed.value == fed_at
# --8<-- [end:restart]
