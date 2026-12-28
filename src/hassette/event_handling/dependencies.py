"""Dependencies are special annotated types that extract data from events.

These are designed to be used in event handlers to automatically extract commonly used
data from events without boilerplate code.

For example, instead of writing:

```python
async def handle_state_change(event: RawStateChangeEvent):
    new_state = event.payload.data.new_state
    # do something with new_state
```

You can use the `StateNew` dependency:
```python
from hassette import D, states

async def handle_state_change(new_state: D.StateNew[states.ButtonState]):
    # do something with new_state
```

Hassette will automatically extract the value from the incoming event, cast it to the correct type,
and pass it to your handler.

If you need to write your own dependencies, you can easily do so by annotating
your parameter(s) with `Annotated` and either using an existing accessor from
[accessors][hassette.event_handling.accessors] or writing your own accessor function.

Examples:
    Extracting the new state object from a RawStateChangeEvent
    ```python
    from hassette import D, states

    async def handle_state_change(new_state: D.StateNew[states.ButtonState]):
        # new_state is automatically extracted and typed as states.ButtonState
        print(new_state.state)
    ```

    Extracting the entity_id from any HassEvent
    ```python
    from hassette import D

    async def handle_event(entity_id: D.EntityId):
        # entity_id is automatically extracted
        print(entity_id)
    ```

    Writing your own dependency
    ```python
    from pathlib import Path

    from typing import Annotated
    from hassette import A

    async def handle_event(
        file_paths: Annotated[frozenset[Path], A.get_path("payload.data.changed_file_paths")],
    ):
        # do something with file_paths
    ```

"""

import typing
from collections.abc import Callable
from typing import Annotated, TypeAlias, TypeVar

from hassette.const.misc import MISSING_VALUE, FalseySentinel
from hassette.di import AnnotationDetails, identity
from hassette.events import HassContext
from hassette.events import TypedStateChangeEvent as ActualTypedStateChangeEvent
from hassette.exceptions import DependencyResolutionError
from hassette.types import StateT
from hassette.utils.func_utils import callable_stable_name

from . import accessors as A

if typing.TYPE_CHECKING:
    from hassette.events import (
        HassEvent,
        RawStateChangeEvent,  # noqa: F401  # used as forward ref in AnnotationDetails["RawStateChangeEvent"]
    )

EventT = TypeVar("EventT")
ReturnT = TypeVar("ReturnT")
EventDataT = TypeVar("EventDataT")


def ensure_present(accessor: Callable[[EventT], ReturnT]) -> Callable[[EventT], ReturnT]:
    """Wrap an accessor to raise if it returns None or MISSING_VALUE.

    Args:
        accessor: The accessor function to wrap

    Returns:
        Wrapped accessor that validates the return value
    """
    accessor_name = callable_stable_name(accessor)

    def wrapper(event: EventT) -> ReturnT:
        result = accessor(event)

        if result is None or result is MISSING_VALUE:
            raise DependencyResolutionError(
                f"The event has no value for a required handler parameter (read with {accessor_name})"
            )

        return result

    return wrapper


def get_single_entity_id(event: "HassEvent") -> str | FalseySentinel:
    """Get the event's entity ID, raising when a service call targets several.

    Raises:
        DependencyResolutionError: The event names more than one entity.
    """
    entity_id = A.get_entity_id(event)
    if isinstance(entity_id, list):
        raise DependencyResolutionError(
            f"The service call targets {len(entity_id)} entities ({', '.join(map(str, entity_id))}), but the handler "
            "asks for one entity ID. Annotate the parameter with D.EntityIds to receive all of them"
        )
    return entity_id


TypedStateChangeEvent: TypeAlias = Annotated[
    # The AnnotationDetails subscript is static-only: it types identity's argument for pyright.
    ActualTypedStateChangeEvent[StateT], AnnotationDetails["RawStateChangeEvent"](identity)
]
"""Convert a RawStateChangeEvent into a TypedStateChangeEvent with typed state objects.

Example:
```python
async def handler(event: D.TypedStateChangeEvent[states.LightState]):
    brightness = event.payload.data.new_state.attributes.brightness
```
"""

StateNew: TypeAlias = Annotated[
    StateT,
    AnnotationDetails["RawStateChangeEvent"](ensure_present(A.get_state_object_new)),
]
"""Extract the new state object from a RawStateChangeEvent.

Example:
```python
async def handler(new_state: D.StateNew[states.LightState]):
    brightness = new_state.attributes.brightness
```
"""

MaybeStateNew: TypeAlias = Annotated[
    StateT | None,
    AnnotationDetails["RawStateChangeEvent"](A.get_state_object_new),
]
"""Extract the new state object from a RawStateChangeEvent, allowing for None.

Example:
```python
async def handler(new_state: D.MaybeStateNew[states.LightState]):
    if new_state:
        brightness = new_state.attributes.brightness
```
"""

StateOld: TypeAlias = Annotated[
    StateT,
    AnnotationDetails["RawStateChangeEvent"](ensure_present(A.get_state_object_old)),
]
"""Extract the old state object from a RawStateChangeEvent.

Example:
```python
async def handler(old_state: D.StateOld[states.LightState]):
    previous_brightness = old_state.attributes.brightness
```
"""

MaybeStateOld: TypeAlias = Annotated[
    StateT | None,
    AnnotationDetails["RawStateChangeEvent"](A.get_state_object_old),
]
"""Extract the old state object from a RawStateChangeEvent, allowing for None.

Example:
```python
async def handler(old_state: D.MaybeStateOld[states.LightState]):
    if old_state:
        previous_brightness = old_state.attributes.brightness
```
"""

EntityId: TypeAlias = Annotated[str, AnnotationDetails(ensure_present(get_single_entity_id))]
"""Extract the entity_id from a HassEvent.

Returns the entity ID string (e.g., "light.bedroom"). A service call that targets several entities skips the handler;
use `EntityIds` to handle those.

Example:
```python
async def handler(entity_id: D.EntityId):
    self.logger.info("Entity: %s", entity_id)
```
"""

MaybeEntityId: TypeAlias = Annotated[str | FalseySentinel, AnnotationDetails(get_single_entity_id)]
"""Extract the entity_id from a HassEvent, returning MISSING_VALUE sentinel if not present.

A service call that targets several entities skips the handler, as with `EntityId`.
"""

EntityIds: TypeAlias = Annotated[list[str], AnnotationDetails(ensure_present(A.get_entity_ids))]
"""Extract every entity ID a HassEvent names, always as a list.

A service call can target several entities at once. Entities it reaches through an area, device or label target aren't
included.

Example:
```python
async def handler(entity_ids: D.EntityIds):
    for entity_id in entity_ids:
        self.logger.info("Entity: %s", entity_id)
```
"""

Domain: TypeAlias = Annotated[str, AnnotationDetails(ensure_present(A.get_domain))]
"""Extract the domain from a HassEvent.

Returns the domain string (e.g., "light", "sensor") from the event payload or entity_id.

Example:
```python
async def handler(domain: D.Domain):
    if domain == "light":
        self.logger.info("Light entity event")
```
"""

MaybeDomain: TypeAlias = Annotated[str | FalseySentinel, AnnotationDetails(A.get_domain)]
"""Extract the domain from a HassEvent, returning MISSING_VALUE sentinel if not present."""

EventContext: TypeAlias = Annotated[HassContext, AnnotationDetails(A.get_context)]
"""Extract the context object from a HassEvent.

Returns the Home Assistant context object containing metadata about the event
origin (user_id, parent_id, etc.).

Example:
```python
async def handler(context: D.EventContext):
    if context.user_id:
        self.logger.info("Triggered by user: %s", context.user_id)
```
"""

EventData: TypeAlias = Annotated[
    EventDataT,
    AnnotationDetails(ensure_present(A.get_path("payload.data"))),
]
"""Extract the typed data from an event's payload.

With ``Bus.emit``, the handler receives the emitted object as is.

With a custom Home Assistant event (one fired from a script or automation), the event's JSON data is validated
into the annotated pydantic model or dataclass. Invalid data skips the handler with an error naming the field.

Example:
```python
async def handler(data: D.EventData[MyData]):
    print(data.some_field)
```
"""

SwitchCommand: TypeAlias = Annotated[bool, AnnotationDetails(ensure_present(A.get_path("payload.data.value")))]
"""The on/off value a toggle of an app-declared switch commands: ``True`` for on.

Use in the ``on_toggle`` handler of ``self.integration.add_switch``. The switch keeps its state until the
handler calls ``set()``, so set it first to show the change in Home Assistant straight away.

Example:
```python
async def on_show_toggled(self, on: D.SwitchCommand):
    await self.show.set(on)
    ...
```
"""

MessageData: TypeAlias = Annotated[
    EventDataT,
    AnnotationDetails(ensure_present(A.get_path("payload.data.data"))),
]
"""Extract a hass-hassette message's ``data``, validated into the annotated pydantic model or dataclass.

Use with ``Bus.on_hassette_message``. A message sent without ``data`` validates ``{}``, so fields with
defaults pass and a required field fails. Invalid data skips the handler with an error naming the field.

Example:
```python
@dataclass
class TrackerDone:
    room: str | None = None


async def on_tracker_done(self, data: D.MessageData[TrackerDone]):
    print(data.room)
```
"""
