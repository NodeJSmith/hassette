import inspect
from collections.abc import Coroutine
from typing import Any

from hassette.models.states import LockState
from hassette.models.states.base import StringStateValue
from hassette.models.states.lock import LockAttributes

from .base import BaseEntity, BaseEntitySyncFacade


class LockEntity(BaseEntity[LockState, StringStateValue]):
    @property
    def attributes(self) -> LockAttributes:
        return self.state.attributes

    @property
    def sync(self) -> "LockEntitySyncFacade":
        """Return the typed synchronous facade for this entity."""
        return self._get_or_create_sync(LockEntitySyncFacade)

    @inspect.markcoroutinefunction
    def lock(
        self,
        *,
        code: str | None = None,
    ) -> Coroutine[Any, Any, None]:
        """Locks a lock.

        Args:
            code: Code used to lock the lock.
        """
        return self.api.call_service(
            domain=self.domain,
            service="lock",
            target={"entity_id": self.entity_id},
            code=code,
        )

    @inspect.markcoroutinefunction
    def open(
        self,
        *,
        code: str | None = None,
    ) -> Coroutine[Any, Any, None]:
        """Opens a lock.

        Args:
            code: Code used to open the lock.
        """
        return self.api.call_service(
            domain=self.domain,
            service="open",
            target={"entity_id": self.entity_id},
            code=code,
        )

    @inspect.markcoroutinefunction
    def unlock(
        self,
        *,
        code: str | None = None,
    ) -> Coroutine[Any, Any, None]:
        """Unlocks a lock.

        Args:
            code: Code used to unlock the lock.
        """
        return self.api.call_service(
            domain=self.domain,
            service="unlock",
            target={"entity_id": self.entity_id},
            code=code,
        )


class LockEntitySyncFacade(BaseEntitySyncFacade[LockState, StringStateValue]):
    """Synchronous facade for LockEntity service methods."""

    def lock(
        self,
        *,
        code: str | None = None,
    ) -> None:
        """Locks a lock.

        Args:
            code: Code used to lock the lock.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="lock",
            target={"entity_id": self.entity.entity_id},
            code=code,
        )

    def open(
        self,
        *,
        code: str | None = None,
    ) -> None:
        """Opens a lock.

        Args:
            code: Code used to open the lock.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="open",
            target={"entity_id": self.entity.entity_id},
            code=code,
        )

    def unlock(
        self,
        *,
        code: str | None = None,
    ) -> None:
        """Unlocks a lock.

        Args:
            code: Code used to unlock the lock.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="unlock",
            target={"entity_id": self.entity.entity_id},
            code=code,
        )
