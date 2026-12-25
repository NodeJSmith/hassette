"""``AppTestHarness(restored_entities=...)``: declared entities start with what the last run left (#4623)."""

import logging
from pathlib import Path

import pytest
from whenever import Date, Instant, ZonedDateTime

from hassette import App, AppConfig, D
from hassette.integration import EntityState
from hassette.testing import AppTestHarness
from hassette.testing.app_harness import construct_app, start_app_instance

CONFIG = {"instance_name": "visits"}


class VisitsApp(App[AppConfig]):
    """Declares one entity of each kind and records what each handle reads while the app starts."""

    async def on_initialize(self) -> None:
        self.visits = self.integration.add_sensor("visits", name="Visits", state_class="total")
        self.last_visit = self.integration.add_sensor("last_visit", name="Last visit", device_class="timestamp")
        self.vet_day = self.integration.add_sensor("vet_day", name="Vet day", device_class="date")
        self.mode = self.integration.add_sensor("mode", name="Mode", device_class="enum", options=["home", "away"])
        self.paused = self.integration.add_switch("paused", name="Paused", on_toggle=self.on_paused)
        self.occupied = self.integration.add_binary_sensor("occupied", name="Occupied")
        self.integration.add_button("clear", name="Clear", on_press=self.on_clear)
        self.start_values = {
            "visits": self.visits.value,
            "last_visit": self.last_visit.value,
            "vet_day": self.vet_day.value,
            "mode": self.mode.value,
            "paused": self.paused.state.value,
            "occupied": self.occupied.is_on,
        }
        self.start_attributes = self.visits.attributes

    async def on_paused(self, on: D.SwitchCommand) -> None:
        await self.paused.set(on)

    async def on_clear(self) -> None:
        await self.visits.set(0)


class DeclaresNothingApp(App[AppConfig]):
    pass


def states_of(harness: AppTestHarness) -> dict[str, EntityState]:
    return {entity.declaration.key: entity.state for entity in harness.integration_entities}


async def test_on_initialize_reads_restored_values_and_the_commit_keeps_them() -> None:
    restored = {
        "visits": 21.5,
        "last_visit": ZonedDateTime(2026, 1, 1, 8, tz="Europe/Paris"),
        "vet_day": Date(2026, 2, 3),
        "mode": "away",
        "paused": True,
        "occupied": False,
    }
    expected = {**restored, "last_visit": Instant.from_utc(2026, 1, 1, 7)}
    async with AppTestHarness(VisitsApp, CONFIG, restored_entities=restored) as harness:
        assert harness.app.start_values == expected
        assert isinstance(harness.app.start_values["last_visit"], Instant)
        committed = {key: state.value for key, state in states_of(harness).items()}
        assert committed == {**expected, "clear": None}
        assert harness.app.visits.value == 21.5


async def test_entities_without_a_restored_value_start_at_their_default() -> None:
    async with AppTestHarness(VisitsApp, CONFIG, restored_entities={"visits": 3}) as harness:
        assert harness.app.start_values == {
            "visits": 3,
            "last_visit": None,
            "vet_day": None,
            "mode": None,
            "paused": False,
            "occupied": None,
        }


async def test_entity_state_restores_attributes_as_a_json_copy() -> None:
    attributes = {"rooms": ("hall", "den")}
    restored = {"visits": EntityState(4, attributes)}
    async with AppTestHarness(VisitsApp, CONFIG, restored_entities=restored) as harness:
        assert harness.app.start_values["visits"] == 4
        assert harness.app.start_attributes == {"rooms": ["hall", "den"]}
        assert states_of(harness)["visits"] == EntityState(4, {"rooms": ["hall", "den"]})


async def test_values_reach_an_app_started_by_the_test() -> None:
    async with AppTestHarness(VisitsApp, CONFIG, restored_entities={"visits": 7}, start_app=False) as harness:
        await harness.start_app()
        assert harness.app.start_values["visits"] == 7


async def test_a_set_after_the_restore_replaces_it() -> None:
    async with AppTestHarness(VisitsApp, CONFIG, restored_entities={"visits": 7, "paused": True}) as harness:
        await harness.simulate_button_press("clear")
        await harness.simulate_switch_toggle("paused", False)
        assert states_of(harness)["visits"].value == 0
        assert states_of(harness)["paused"].value is False


async def test_a_set_during_init_wins_over_the_restored_value() -> None:
    class CountsStartsApp(App[AppConfig]):
        async def on_initialize(self) -> None:
            starts = self.integration.add_sensor("starts", name="Starts", state_class="total")
            previous = starts.value
            assert previous == 4
            await starts.set(5)
            self.read_back = starts.value

    async with AppTestHarness(CountsStartsApp, CONFIG, restored_entities={"starts": 4}) as harness:
        assert harness.app.read_back == 5
        assert states_of(harness)["starts"].value == 5


async def test_one_harness_feeds_the_next_like_a_restart(tmp_path: Path) -> None:
    """The documented restart recipe. An unavailable entity comes back unknown, as its mark is never stored."""
    async with AppTestHarness(VisitsApp, CONFIG, tmp_path=tmp_path) as first:
        await first.app.visits.set(9, attributes={"by": "cat"})
        await first.app.last_visit.set_unavailable()
        left = states_of(first)
        assert left["last_visit"].is_unavailable

    async with AppTestHarness(VisitsApp, CONFIG, tmp_path=tmp_path, restored_entities=left) as second:
        assert second.app.start_values["visits"] == 9
        assert second.app.start_attributes == {"by": "cat"}
        assert second.app.last_visit.is_unknown


async def test_entities_do_not_survive_on_a_shared_tmp_path_alone(tmp_path: Path) -> None:
    async with AppTestHarness(VisitsApp, CONFIG, tmp_path=tmp_path) as first:
        await first.app.visits.set(9)
    async with AppTestHarness(VisitsApp, CONFIG, tmp_path=tmp_path) as second:
        assert second.app.start_values["visits"] is None


async def test_a_value_the_declaration_rejects_resets_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    restored = {"mode": 5, "paused": "yes", "last_visit": "2026-01-01T07:00:00Z"}
    with caplog.at_level(logging.WARNING):
        async with AppTestHarness(VisitsApp, CONFIG, restored_entities=restored) as harness:
            assert harness.app.start_values["mode"] is None
            assert harness.app.start_values["paused"] is False
            assert harness.app.start_values["last_visit"] is None
            assert states_of(harness)["mode"] == EntityState()
    resets = [record.getMessage() for record in caplog.records if "doesn't fit its changed declaration" in record.msg]
    assert len(resets) == 3


async def test_undeclared_keys_and_buttons_are_ignored_without_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    restored = {"old_count": 3, "clear": 5}
    with caplog.at_level(logging.WARNING):
        async with AppTestHarness(VisitsApp, CONFIG, restored_entities=restored) as harness:
            states = states_of(harness)
            assert "old_count" not in states
            assert states["clear"] == EntityState()
            assert harness.app.start_values["visits"] is None
    warnings = [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]
    assert not [message for message in warnings if any(key in message for key in restored)]


@pytest.mark.parametrize("app_cls", [VisitsApp, DeclaresNothingApp])
async def test_the_commit_counts_an_undeclared_key_as_removed(
    app_cls: type[App[AppConfig]], caplog: pytest.LogCaptureFixture
) -> None:
    """As in production, whose stored rows the commit replaces, even when the app declares nothing."""
    with caplog.at_level(logging.INFO):
        async with AppTestHarness(app_cls, CONFIG, restored_entities={"old": 3}) as harness:
            assert "old" not in states_of(harness)
    commits = [record for record in caplog.records if record.msg.startswith("Committed the declared entities")]
    assert [vars(record)["removed"] for record in commits] == [1]


async def test_the_commit_counts_a_restored_entity_as_kept(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        async with AppTestHarness(VisitsApp, CONFIG, restored_entities={"visits": 3, "paused": True}):
            pass
    commits = [record for record in caplog.records if record.msg.startswith("Committed the declared entities")]
    assert [(vars(record)["added"], vars(record)["kept"], vars(record)["removed"]) for record in commits] == [(5, 2, 0)]


async def test_a_reload_restores_what_the_app_committed_not_the_supplied_value() -> None:
    async with AppTestHarness(VisitsApp, CONFIG, restored_entities={"visits": 3, "paused": True}) as harness:
        await harness.app.visits.set(8)
        await harness.app.shutdown()

        root = harness.require_harness()
        reloaded = await construct_app(root, VisitsApp, CONFIG)
        await start_app_instance(root, reloaded)
        assert reloaded.start_values["visits"] == 8
        assert reloaded.start_values["paused"] is True


@pytest.mark.parametrize(
    ("restored", "match"),
    [
        pytest.param({"sensor.visits": 3}, "not a Home Assistant entity ID", id="entity-id"),
        pytest.param({"visits": [1, 2]}, "no entity can hold", id="list"),
        pytest.param({"visits": float("nan")}, "finite", id="nan"),
        pytest.param({"visits": EntityState(3, {"x": object()})}, "JSON-serializable", id="attributes"),
    ],
)
def test_what_no_entity_could_have_saved_raises_from_the_constructor(restored: dict, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        AppTestHarness(VisitsApp, CONFIG, restored_entities=restored)
