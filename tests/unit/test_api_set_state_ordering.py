"""Model test: awaited ``set_state`` calls never lose an attribute a previous awaited write added.

A fake Home Assistant keeps the authoritative state and queues each change's ``state_changed`` event. A seeded
random script interleaves awaited writes, deletes, writes whose POST applies but whose answer is lost or
unusable, and the delayed, in-order delivery of those events to a real ``StateProxy``. After every awaited write
(never two overlapping on one entity), Home Assistant's attributes must be exactly the ones every write since the
entity's last delete set, including a write that raised after Home Assistant applied it.
"""

import random
from typing import Any
from unittest.mock import AsyncMock

import pytest

from hassette.exceptions import OutcomeUnknownError
from hassette.testing import make_full_state_change_event
from tests.unit.conftest import FakeHomeAssistant, accept_state_events, make_api

ENTITY_ID = "sensor.test"
SEEDS = range(12)
STEPS = 14
POST_MODES_BY_SCENARIO = {
    "deletes_only": ["ok"],
    "lost_replies": ["ok", "lost"],
    "malformed_replies": ["ok", "no_last_updated", "not_a_dict"],
}


@pytest.mark.parametrize("scenario", POST_MODES_BY_SCENARIO)
@pytest.mark.parametrize("seed", SEEDS)
async def test_awaited_writes_keep_every_attribute_a_previous_write_added(scenario: str, seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - a reproducible script, not security
    ha = FakeHomeAssistant(ENTITY_ID)
    api = make_api()
    proxy = accept_state_events(api)
    api.rest_request = AsyncMock(side_effect=ha.rest_request)
    expected: dict[str, Any] = {}
    script: list[str] = []

    async def deliver(count: int) -> None:
        for _ in range(min(count, len(ha.pending))):
            old, new = ha.pending.pop(0)
            await proxy.apply_state_change(make_full_state_change_event(ENTITY_ID, old, new))

    for step in range(STEPS):
        if rng.random() < 0.6:
            await deliver(rng.randint(0, 3))
        if ha.state is not None and rng.random() < 0.2:
            script.append("delete")
            await api.delete_entity(ENTITY_ID)
            expected = {}
            continue
        ha.post_mode = rng.choice(POST_MODES_BY_SCENARIO[scenario])
        script.append(f"set#{step}:{ha.post_mode}")
        expected[f"k{step}"] = step
        try:
            await api.set_state(ENTITY_ID, "on", {f"k{step}": step})
        except OutcomeUnknownError:
            assert ha.post_mode == "lost"
        assert ha.state is not None
        assert ha.state["attributes"] == expected, f"{scenario} seed {seed} lost attributes after {script}"
