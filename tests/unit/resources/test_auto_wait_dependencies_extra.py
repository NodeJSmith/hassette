"""Supplementary tests for Resource._auto_wait_dependencies().

Most branches of _auto_wait_dependencies() are covered by
tests/unit/test_resource_depends_on.py. This file closes the two branches that file
does not exercise:

- depends_on declared on an app raises RuntimeError (it only orders Hassette's own services)
- Dedup-by-instance-identity: a single child instance satisfying two declared dep types
  is only waited on once, not twice
"""

from typing import ClassVar
from unittest.mock import AsyncMock

import pytest

from hassette.resources.base import Resource
from hassette.types.enums import ResourceRole
from tests.support.factories import wire_dependent_resource
from tests.support.mock_hassette import make_mock_hassette


class DepA(Resource):
    async def on_initialize(self) -> None:
        pass


class DepB(Resource):
    async def on_initialize(self) -> None:
        pass


class MultiDep(DepA, DepB):
    """A single concrete type that is-a both declared dependency types."""

    async def on_initialize(self) -> None:
        pass


class AppLikeResource(Resource):
    """Resource with role=APP and a non-empty depends_on — the unsupported combination."""

    role: ClassVar[ResourceRole] = ResourceRole.APP
    depends_on: ClassVar[list[type[Resource]]] = [DepA]

    async def on_initialize(self) -> None:
        pass


class ResourceWithDepAB(Resource):
    depends_on: ClassVar[list[type[Resource]]] = [DepA, DepB]

    async def on_initialize(self) -> None:
        pass


async def test_app_role_with_depends_on_raises_runtime_error() -> None:
    """An app that declares depends_on raises, and the message says to remove it."""
    hassette = make_mock_hassette(sealed=False)
    resource = AppLikeResource(hassette=hassette)

    with pytest.raises(RuntimeError, match=r"apps can't use it: .* Remove it from the app"):
        await resource._auto_wait_dependencies()


async def test_single_instance_satisfying_multiple_dep_types_is_deduped() -> None:
    """A dep instance matching two declared dep types is only passed to wait_for_ready once."""
    hassette = make_mock_hassette(sealed=False)
    hassette.wait_for_ready = AsyncMock(return_value=True)
    resource, (shared,) = wire_dependent_resource(hassette, ResourceWithDepAB, MultiDep)

    await resource._auto_wait_dependencies()

    # DepA and DepB both match `shared` (isinstance is true for both), but it must
    # appear exactly once in the list passed to wait_for_ready.
    hassette.wait_for_ready.assert_called_once_with([shared])
