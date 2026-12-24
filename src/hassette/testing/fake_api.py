"""FakeApi: the ``Api`` an app gets under ``AppTestHarness``."""

import copy
import json
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, cast

from hassette.api import Api
from hassette.api.helpers import DOMAIN_DISPATCH, ID_KEYS
from hassette.api.writes import ApiWrite
from hassette.exceptions import HttpRequestError
from hassette.resources.base import Resource
from hassette.testing._factories import clock_stamp, make_full_state_change_event
from hassette.testing.api_call import (
    ApiCall,
    Differences,
    ExpectedCall,
    MatchRule,
    call_from_write,
    compare_call,
    expect_call,
    filter_calls,
    validate_method,
)
from hassette.testing.fake_helpers import HelperStore
from hassette.testing.fake_states import FakeStates, StateChange
from hassette.utils.request_utils import json_dump, unwrap_secrets

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import aiohttp

    from hassette import Hassette
    from hassette.api.writes import WireRequest, WsRequest
    from hassette.core.api_write_recorder import ApiWriteHandle
    from hassette.exceptions import CommandRejectedError


@dataclass(frozen=True)
class FakeResponse:
    """The parts of an ``aiohttp.ClientResponse`` that ``Api``'s state methods read."""

    status: HTTPStatus
    body: Any = None

    @property
    def reason(self) -> str:
        return self.status.phrase

    async def json(self) -> Any:
        return self.body


def unanswered(request: str) -> NotImplementedError:
    """The error for a request the fake has no answer to, naming the request and what a test can do."""
    return NotImplementedError(
        f"FakeApi has no answer for {request}. Seed state with AppTestHarness.set_state() if the app is reading an "
        "entity, or mock the Api method it calls, e.g. harness.api.get_history = AsyncMock(return_value=[])."
    )


def require_json_encodable(message: dict[str, Any]) -> None:
    """Raise ``TypeError`` for a message the real WebSocket couldn't send.

    aiohttp's ``send_json`` encodes with plain ``json.dumps``. REST writes use the more lenient ``json_dump``.
    """
    json.dumps(message)


class FakeApi(Api):
    """An ``Api`` that answers from the harness's states instead of Home Assistant, and records what the app asked for.

    Every method but ``get_notify_services`` is production's own. Only the last step is replaced: ``send_write`` records
    the write before sending it, and the transports (``ws_send_and_wait``, ``ws_send_json``, ``rest_request``) answer
    it. A request they have no answer for raises ``NotImplementedError``.

    Reads see the states and helpers the test seeded. ``set_state`` and ``delete_entity`` change what later reads
    return and send the ``state_changed`` event Home Assistant would, so the app's handlers for it run; a write that
    changes nothing sends none. A service call changes no state. One that asks for a response gets an empty one; mock
    ``call_service`` to return data.

    Needs a harness root, which holds the states: ``AppTestHarness`` builds one for its app.

    A method replaced with a mock records nothing, and neither do the methods that call it: with ``call_service``
    mocked, assert the app's ``turn_on`` calls on that mock.

    Example::

        async with AppTestHarness(MotionLights, config={"instance_name": "motion_lights"}) as harness:
            await harness.set_state("binary_sensor.motion", "off")
            await harness.simulate_state_change("binary_sensor.motion", new_value="on")
            harness.api.assert_called("turn_on", entity_id="light.kitchen")
    """

    calls: list[ApiCall]
    """Every write the app made, oldest first."""
    notify_services: list[str]
    """Notifier names ``get_notify_services()`` returns. Seed it in tests: ``harness.api.notify_services = [...]``."""
    helper_store: HelperStore
    """The stored helper definitions ``helpers`` reads and writes. Seed it with ``AppTestHarness.seed_helper()``."""

    def __init__(self, hassette: "Hassette", *, parent: Resource | None = None) -> None:
        """Build the fake on a harness root.

        Raises:
            TypeError: If ``hassette`` isn't a harness root, so there are no states to answer from.
        """
        states = getattr(hassette, "fake_states", None)
        if not isinstance(states, FakeStates):
            raise TypeError(
                "FakeApi answers from a test harness's states, so it needs the harness's root. "
                "Use AppTestHarness, or pass HassetteHarness.hassette."
            )
        super().__init__(hassette, parent=parent)
        self._states = states
        self.reset()

    def reset(self) -> None:
        """Clear the recorded calls, the seeded notifiers and the stored helpers. Entity states stay.

        Each is replaced rather than emptied, so a list saved from ``calls`` earlier keeps its contents.
        """
        self.calls = []
        self.notify_services = []
        self.helper_store = HelperStore()

    async def send_write(
        self,
        write: ApiWrite,
        *,
        prepare: "Callable[[], Awaitable[WireRequest]] | None" = None,
        on_rejected: "Callable[[CommandRejectedError, WsRequest], Exception] | None" = None,
    ) -> Any:
        """Record the write, then send it as production does. A write that then fails stays recorded."""
        self.calls.append(call_from_write(write))
        return await super().send_write(write, prepare=prepare, on_rejected=on_rejected)

    async def ws_send_and_wait(
        self, *, retry_on_timeout: bool = True, record: "ApiWriteHandle | None" = None, **data: Any
    ) -> Any:
        """Answer a WebSocket message, or raise ``NotImplementedError``.

        Raises:
            TypeError: If the message holds a value JSON can't encode, as when the real transport sends it.
        """
        require_json_encodable(data)
        message_type = str(data.pop("type", None))
        if message_type == "get_states":
            return self._states.all()
        if message_type == "call_service":
            return {"context": {"id": None, "parent_id": None, "user_id": None}, "response": {}}
        if message_type == "fire_event":
            return {}
        domain, _, command = message_type.partition("/")
        if domain in DOMAIN_DISPATCH:
            id_key = ID_KEYS[domain]
            if command == "list":
                return self.helper_store.items(domain)
            if command == "create":
                return self.helper_store.create(domain, data)
            if command == "update":
                return self.helper_store.update(domain, data.pop(id_key), data)
            if command == "delete":
                return self.helper_store.delete(domain, data[id_key])
        raise unanswered(f"the WebSocket message {message_type!r}")

    async def ws_send_json(self, *, record: "ApiWriteHandle | None" = None, **data: Any) -> None:
        """Accept a service call nobody waits for; any other message raises ``NotImplementedError``.

        Raises:
            TypeError: If the message holds a value JSON can't encode, as when the real transport sends it.
        """
        require_json_encodable(data)
        if data.get("type") != "call_service":
            raise unanswered(f"the WebSocket message {data.get('type')!r}")

    async def rest_request(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        suppress_error_message: bool = False,
        **kwargs: Any,
    ) -> "aiohttp.ClientResponse":
        """Answer a request for one entity's state, or raise ``NotImplementedError``.

        Raises:
            EntityNotFoundError: If a GET or DELETE names an entity that doesn't exist.
            HttpRequestError: If a POST has no state, which Home Assistant rejects.
        """
        response = await self._answer_state_request(method.upper(), url, data or {})
        return cast("aiohttp.ClientResponse", response)

    async def _answer_state_request(self, method: str, url: str, body: dict[str, Any]) -> FakeResponse:
        collection, _, entity_id = url.strip("/").partition("/")
        if collection != "states" or not entity_id or method not in ("GET", "POST", "DELETE"):
            raise unanswered(f"{method} {url}")
        if method == "GET":
            return FakeResponse(HTTPStatus.OK, self._states.require(entity_id))
        if method == "DELETE":
            await self._send_change(entity_id, self._states.change_for_delete(entity_id))
            return FakeResponse(HTTPStatus.NO_CONTENT)
        if body.get("state") is None:
            raise HttpRequestError(HTTPStatus.BAD_REQUEST, "No state specified.", method=method, url=url)
        # Encoded as the real transport encodes it, so what is stored holds only what JSON carries.
        sent = json.loads(json_dump(unwrap_secrets(body)))
        stamp = clock_stamp(self.hassette.clock)
        change = self._states.change_for_write(entity_id, str(sent["state"]), sent.get("attributes") or {}, stamp)
        if change is None:
            return FakeResponse(HTTPStatus.OK, self._states.get(entity_id))
        # A copy: the event's own dict goes to the state cache and every handler.
        reply = copy.deepcopy(change.new_state)
        await self._send_change(entity_id, change)
        return FakeResponse(HTTPStatus.OK, reply)

    async def _send_change(self, entity_id: str, change: StateChange) -> None:
        """Carry out an app's write by sending its ``state_changed`` event; the root stores the change as it does."""
        event = make_full_state_change_event(
            entity_id, change.old_state, change.new_state, time_fired=clock_stamp(self.hassette.clock)
        )
        await self.hassette.send_event(event)

    async def get_notify_services(self) -> list[str]:
        """Return the notifier names seeded on ``notify_services`` (none by default)."""
        return sorted(self.notify_services)

    def get_calls(self, method: str | None = None) -> list[ApiCall]:
        """Return the recorded calls, optionally only those of one method.

        Args:
            method: An ``Api`` write method, or a helper write such as ``create_input_boolean``. ``turn_on``,
                ``turn_off``, ``toggle`` and ``notify`` select the ``call_service`` calls they stand for, however
                the app made them.

        Returns:
            A new list of the recorded ``ApiCall`` objects, in their recorded form: a ``turn_on`` call has
            ``method="call_service"`` and its ids in ``kwargs["target"]["entity_id"]``, a list even for one entity.
            The list is yours to change, but changing a record changes what later assertions see.

        Raises:
            ValueError: If ``method`` is never recorded.
        """
        if method is None:
            return list(self.calls)
        validate_method(method)
        return filter_calls(self.calls, method)

    def assert_called(self, method: str, **kwargs: Any) -> None:
        """Assert that at least one call matches ``method`` and every given argument.

        Arguments the call has and the assertion doesn't give are ignored. Write the assertion like the call it
        checks: ``assert_called("turn_on", entity_id="light.kitchen")`` finds that call whether the app used
        ``turn_on`` or ``call_service``, and whether it passed the id as a string, a list, a target or a keyword.
        Expected ids must all be in the same call, which may name others. For a service call, an expected None matches
        an argument that was None or left out. ``unittest.mock.ANY`` matches any value the call has; as an id
        (``entity_id=ANY``), it matches a call that names at least one. ``target=ANY`` isn't supported, and neither is
        giving ``target`` together with a target keyword such as ``entity_id``.

        Args:
            method: Method name to check, as for :meth:`get_calls`.
            **kwargs: Expected arguments. For a service call, extra service data can be given alongside them.

        Raises:
            AssertionError: If no call matches.
            ValueError: If the method, an argument or an id can never match a recorded call.
        """
        self._assert_some_call_matches(method, kwargs, "all")

    def assert_called_partial(self, method: str, **kwargs: Any) -> None:
        """Assert that at least one call matches; the same as :meth:`assert_called`, named for its partial match."""
        self.assert_called(method, **kwargs)

    def assert_called_exact(self, method: str, **kwargs: Any) -> None:
        """Assert that at least one call has exactly the given arguments and no others.

        The call must name the same set of ids. For a service call, some arguments may be left out of the assertion:
        ``return_response`` counts as False, ``wait_for_ack`` as the value of ``return_response`` (a call that asks for
        a response always waits), and the domain of ``turn_on``, ``turn_off`` and ``toggle`` comes from the entity id.

        Args:
            method: Method name to check, as for :meth:`get_calls`.
            **kwargs: The arguments expected in at least one call.

        Raises:
            AssertionError: If no call matches.
            ValueError: If the method, an argument or an id can never match a recorded call.

        Example::

            await api.turn_off("light.x", transition=2)
            api.assert_called("turn_off", entity_id="light.x")                      # passes
            api.assert_called_exact("turn_off", entity_id="light.x")                # fails: transition isn't given
            api.assert_called_exact("turn_off", entity_id="light.x", transition=2)  # passes
        """
        self._assert_some_call_matches(method, kwargs, "same")

    def assert_not_called(self, method: str, **kwargs: Any) -> None:
        """Assert that no call matches ``method`` and every given argument.

        Expected ids mean "none of these": ``assert_not_called("turn_on", entity_id=["light.a", "light.b"])`` fails if
        the app turned on either one, alone or with others.

        Args:
            method: Method name to check, as for :meth:`get_calls`.
            **kwargs: Arguments a call must match to count. Without any, every call to ``method`` counts.

        Raises:
            AssertionError: If a call matches.
            ValueError: If the method, an argument or an id can never match a recorded call.
        """
        expected = expect_call(method, kwargs)
        matching = self._matching_calls(method, expected, "any")
        if matching:
            described = f" with kwargs {kwargs!r}" if kwargs else ""
            raise AssertionError(
                f"Expected '{method}' not to have been called{described}, but it was called {len(matching)} "
                f"matching time(s). Matching calls: {[call.kwargs for call in matching]}"
            )

    def assert_call_count(self, method: str, count: int, **kwargs: Any) -> None:
        """Assert that exactly ``count`` calls match ``method`` and every given argument.

        Args:
            method: Method name to check, as for :meth:`get_calls`.
            count: Expected number of calls (positional).
            **kwargs: Arguments a call must match to count, compared as in :meth:`assert_called`.

        Raises:
            AssertionError: If the number of matching calls differs.
            ValueError: If the count is negative, or the method, an argument or an id can never match a recorded call.
        """
        expected = expect_call(method, kwargs)
        if count < 0:
            raise ValueError(f"assert_call_count() count must be non-negative, got {count}.")
        actual = len(self._matching_calls(method, expected, "all"))
        if actual != count:
            described = f" with kwargs {kwargs!r}" if kwargs else ""
            raise AssertionError(
                f"Expected '{method}' to have been called {count} time(s){described}, but it was called {actual} "
                f"{'matching ' if kwargs else ''}time(s)."
            )

    def _matching_calls(self, method: str, expected: ExpectedCall, rule: MatchRule) -> list[ApiCall]:
        return [call for call in filter_calls(self.calls, method) if compare_call(call, expected, rule).is_match]

    def _assert_some_call_matches(self, method: str, kwargs: dict[str, Any], rule: MatchRule) -> None:
        """Raise unless a call matches, describing how the closest one differs."""
        exact = rule == "same"
        expected = expect_call(method, kwargs, exact=exact)
        calls = filter_calls(self.calls, method)
        if not calls:
            raise AssertionError(f"Expected '{method}' to have been called, but it was never called.")
        compared = [compare_call(call, expected, rule) for call in calls]
        if any(differences.is_match for differences in compared):
            return
        index, closest = min(enumerate(compared, start=1), key=lambda item: item[1].count)
        raise AssertionError(
            f"'{method}' was called {len(calls)} time(s), but none matched kwargs {'exactly ' if exact else ''}"
            f"{kwargs!r}. Closest call #{index}: {describe_differences(closest, exact=exact)}. "
            f"Calls recorded: {[call.kwargs for call in calls]}"
        )


def describe_differences(differences: Differences, *, exact: bool) -> str:
    """Spell out a mismatch for an assertion message."""
    described = f"missing={differences.missing!r}; mismatched={differences.mismatched!r}"
    return f"{described}; extra={differences.extra!r}" if exact else described
