"""Runtime dispatch tests for generated domain entity sync facades.

Covers:
    — CoverEntity.sync, ClimateEntity.sync, LightEntity.sync are instances of
      their respective {Domain}EntitySyncFacade, not BaseEntitySyncFacade.
    — CoverEntity.sync.open_cover() dispatches to api.sync.call_service with
      the correct domain/service/target, plus the optional speed kwarg (None
      by default).
    — ClimateEntity.sync.set_temperature(temperature=21.0) passes the param through.
    — LightEntity.sync.turn_on(brightness=128) and .turn_off() route through
      call_service (generated override); isinstance(..., BaseEntitySyncFacade)
      holds (inheritance chain intact).
    — A copied entity's facade acts on the copy, reading .sync leaves equality alone,
      and a deep copy shares the bound Api.
    — LockEntity does NOT expose turn_on/turn_off/toggle (those services don't
      exist for the lock domain in HA).
"""

import copy
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock

import pytest

from hassette.models.entities.base import BaseEntitySyncFacade
from hassette.models.entities.climate import ClimateEntity, ClimateEntitySyncFacade
from hassette.models.entities.cover import CoverEntity, CoverEntitySyncFacade
from hassette.models.entities.light import LightEntitySyncFacade
from hassette.models.entities.lock import LockEntity, LockEntitySyncFacade
from hassette.models.states import ClimateState, CoverState, LockState
from tests.unit.conftest import entity_session, make_api, make_domain_entity, make_light_entity

if TYPE_CHECKING:
    from collections.abc import Callable

    from hassette import Hassette
    from hassette.api.api import Api

COVER_ENTITY_ID = "cover.garage"
CLIMATE_ENTITY_ID = "climate.living_room"
LOCK_ENTITY_ID = "lock.front_door"

# Entity construction helpers


def make_cover_entity(api: "Api") -> "tuple[CoverEntity, Hassette]":
    return make_domain_entity(
        api, entity_id=COVER_ENTITY_ID, state="closed", entity_cls=CoverEntity, state_cls=CoverState
    )


def make_climate_entity(api: "Api") -> "tuple[ClimateEntity, Hassette]":
    return make_domain_entity(
        api, entity_id=CLIMATE_ENTITY_ID, state="heat", entity_cls=ClimateEntity, state_cls=ClimateState
    )


def make_lock_entity(api: "Api") -> "tuple[LockEntity, Hassette]":
    return make_domain_entity(api, entity_id=LOCK_ENTITY_ID, state="locked", entity_cls=LockEntity, state_cls=LockState)


# .sync returns the domain-specific facade type


def test_cover_sync_is_cover_entity_sync_facade() -> None:
    """CoverEntity.sync is a CoverEntitySyncFacade instance, not the base."""
    api = make_api()
    with entity_session(make_cover_entity(api)) as entity:
        assert isinstance(entity.sync, CoverEntitySyncFacade)
        assert type(entity.sync) is CoverEntitySyncFacade


def test_climate_sync_is_climate_entity_sync_facade() -> None:
    """ClimateEntity.sync is a ClimateEntitySyncFacade instance, not the base."""
    api = make_api()
    with entity_session(make_climate_entity(api)) as entity:
        assert isinstance(entity.sync, ClimateEntitySyncFacade)
        assert type(entity.sync) is ClimateEntitySyncFacade


def test_light_sync_is_light_entity_sync_facade() -> None:
    """LightEntity.sync is a LightEntitySyncFacade instance, not the base."""
    api = make_api()
    with entity_session(make_light_entity(api)) as entity:
        assert isinstance(entity.sync, LightEntitySyncFacade)
        assert type(entity.sync) is LightEntitySyncFacade


# Optional-param dispatch: CoverEntity.sync.open_cover()


def test_cover_sync_open_cover_dispatches_call_service() -> None:
    """open_cover() calls api.sync.call_service once with correct domain/service/target, speed defaults to None."""
    api = make_api()
    with entity_session(make_cover_entity(api)) as entity:
        mock_sync = MagicMock()
        api.sync = mock_sync

        entity.sync.open_cover()

        mock_sync.call_service.assert_called_once()
        kwargs = mock_sync.call_service.call_args.kwargs
        assert kwargs["domain"] == "cover"
        assert kwargs["service"] == "open_cover"
        assert kwargs["target"] == {"entity_id": COVER_ENTITY_ID}
        assert kwargs["speed"] is None
        # Pin the full key set so both an unexpected extra kwarg and a missing expected key are caught.
        assert set(kwargs) == {"domain", "service", "target", "speed"}


# Required-param dispatch: ClimateEntity.sync.set_temperature()


def test_climate_sync_set_temperature_passes_param_through() -> None:
    """set_temperature(temperature=21.0) passes the temperature param through to call_service."""
    api = make_api()
    with entity_session(make_climate_entity(api)) as entity:
        mock_sync = MagicMock()
        api.sync = mock_sync

        entity.sync.set_temperature(temperature=21.0)

        # set_temperature forwards all climate params (hvac_mode, target_temp_high,
        # target_temp_low default to None). Assert the meaningful dispatch args
        # without coupling to every optional param.
        mock_sync.call_service.assert_called_once()
        kwargs = mock_sync.call_service.call_args.kwargs
        assert kwargs["domain"] == "climate"
        assert kwargs["service"] == "set_temperature"
        assert kwargs["target"] == {"entity_id": CLIMATE_ENTITY_ID}
        assert kwargs["temperature"] == 21.0


# Optional-param dispatch + inheritance intact: LightEntity.sync.turn_on/turn_off
#
# The turn_on dispatch is also exercised by
# test_entity_coroutine_conversion.test_entity_sync_turn_on_registers. The overlap is
# intentional — that test pins the same dispatch path alongside turn_off and the inheritance check.


def test_light_sync_turn_on_dispatches_via_call_service() -> None:
    """LightEntity.sync.turn_on(brightness=128) routes through call_service (generated override)."""
    api = make_api()
    with entity_session(make_light_entity(api)) as entity:
        mock_sync = MagicMock()
        api.sync = mock_sync

        entity.sync.turn_on(brightness=128)

        # The generated facade forwards all light params (many default to None).
        # Assert the meaningful subset without coupling to every optional param.
        #
        # Note for test authors: this mock records the None-valued
        # optional kwargs as-is. Production drops them — Api._call_service filters
        # `{k: v for k, v in data.items() if v is not None}` before the WebSocket payload — so
        # a kwargs-pinning assertion via the mock sees Nones that never reach HA.
        mock_sync.call_service.assert_called_once()
        kwargs = mock_sync.call_service.call_args.kwargs
        assert kwargs["domain"] == "light"
        assert kwargs["service"] == "turn_on"
        assert kwargs["target"] == {"entity_id": "light.kitchen"}
        assert kwargs["brightness"] == 128


def test_light_sync_turn_off_dispatches_via_call_service() -> None:
    """LightEntity.sync.turn_off() routes through call_service (generated override)."""
    api = make_api()
    with entity_session(make_light_entity(api)) as entity:
        mock_sync = MagicMock()
        api.sync = mock_sync

        entity.sync.turn_off()

        mock_sync.call_service.assert_called_once()
        kwargs = mock_sync.call_service.call_args.kwargs
        assert kwargs["domain"] == "light"
        assert kwargs["service"] == "turn_off"
        assert kwargs["target"] == {"entity_id": "light.kitchen"}


def test_light_sync_inherits_base_entity_sync_facade() -> None:
    """LightEntitySyncFacade is a subclass of BaseEntitySyncFacade (inheritance chain intact)."""
    api = make_api()
    with entity_session(make_light_entity(api)) as entity:
        assert isinstance(entity.sync, BaseEntitySyncFacade)


# Serviceless domain: LockEntity does NOT expose turn_on/turn_off/toggle
#
# Lock has no lock.turn_on / lock.turn_off / lock.toggle services in HA.
# BaseEntity no longer provides these methods, so they must be absent.


def test_lock_sync_is_lock_entity_sync_facade() -> None:
    """LockEntity.sync is a LockEntitySyncFacade instance, not the base."""
    api = make_api()
    with entity_session(make_lock_entity(api)) as entity:
        assert isinstance(entity.sync, LockEntitySyncFacade)
        assert type(entity.sync) is LockEntitySyncFacade


@pytest.mark.parametrize("method", ["turn_on", "turn_off", "toggle"])
def test_lock_entity_does_not_have_base_service_methods(method: str) -> None:
    """LockEntity must not expose turn_on/turn_off/toggle (no such HA services)."""
    api = make_api()
    with entity_session(make_lock_entity(api)) as entity:
        assert not hasattr(entity, method), f"LockEntity should not have {method}"


@pytest.mark.parametrize("method", ["turn_on", "turn_off", "toggle"])
def test_lock_sync_does_not_have_base_service_methods(method: str) -> None:
    """LockEntitySyncFacade must not expose turn_on/turn_off/toggle."""
    api = make_api()
    with entity_session(make_lock_entity(api)) as entity:
        assert not hasattr(entity.sync, method), f"LockEntitySyncFacade should not have {method}"


# Copies and equality


def test_the_sync_facade_of_a_copy_acts_on_the_copy() -> None:
    entity, _ = make_cover_entity(make_api())
    assert entity.sync.entity is entity

    copied = entity.model_copy()

    assert copied.sync.entity is copied


def test_reading_sync_leaves_equality_alone() -> None:
    api = make_api()
    entity, _ = make_cover_entity(api)
    same = entity.model_copy(deep=True)
    assert entity == same

    _ = entity.sync

    assert entity == same


@pytest.mark.parametrize("deep_copy", [copy.deepcopy, lambda entity: entity.model_copy(deep=True)])
def test_a_deep_copy_shares_the_api_and_owns_its_state(deep_copy: "Callable[[CoverEntity], CoverEntity]") -> None:
    class UncopyableApi:
        def __deepcopy__(self, memo: object) -> object:
            raise TypeError("cannot pickle '_asyncio.Task' object")

    entity, _ = make_cover_entity(make_api())
    api = cast("Api", UncopyableApi())
    entity._api = api

    copied = deep_copy(entity)

    assert copied.api is api
    assert copied.state == entity.state
    assert copied.state is not entity.state
