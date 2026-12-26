"""FakeApi: the ``Api`` an app gets under ``AppTestHarness``."""

import copy
import json
from contextvars import ContextVar
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, cast

from hassette.api import Api
from hassette.api.helpers import DOMAIN_DISPATCH, ID_KEYS
from hassette.api.writes import ApiWrite
from hassette.exceptions import CommandRejectedError, HttpRequestError, OutcomeUnknownError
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
from hassette.testing.api_outcomes import OutcomeRules, PendingOutcome, WriteOutcome, check_result, run_outcome
from hassette.testing.fake_helpers import HelperStore
from hassette.testing.fake_states import FakeStates, StateChange
from hassette.utils.request_utils import json_dump, unwrap_secrets

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import aiohttp

    from hassette import Hassette
    from hassette.api.writes import WireRequest, WsRequest
    from hassette.core.api_write_recorder import ApiWriteHandle

SENDING_OUTCOME: ContextVar[PendingOutcome | None] = ContextVar("SENDING_OUTCOME", default=None)
"""The outcome of the write being sent, from ``FakeApi.send_write`` to the transport that applies it.

Set only once nothing but the write itself is left to send, and cleared as the transport takes it, so a read the write
does first, a concurrent write and a write made by an outcome function never see it.
"""


@dataclass(frozen=True)
class FakeResponse:
    """The parts of an ``aiohttp.ClientResponse`` that ``Api``'s state methods read."""

    status: HTTPStatus
    body: Any = None

    @property
    def reason(self) -> str:
        """The standard phrase for ``status``, such as ``Not Found``."""
        return self.status.phrase

    async def json(self) -> Any:
        """Return ``body`` as it was given, with nothing to parse."""
        return self.body


def unanswered(request: str) -> NotImplementedError:
    """The error for a request the fake has no answer to, naming the request and what a test can do."""
    return NotImplementedError(
        f"FakeApi has no answer for {request}. Seed state with AppTestHarness.set_state() if the app is reading an "
        "entity, or mock the Api method it calls, e.g. harness.api.get_history = AsyncMock(return_value=[])."
    )


def unanswered_response(domain: str, service: str) -> NotImplementedError:
    """The error for a service call that asked for response data no test supplied."""
    return NotImplementedError(
        f"FakeApi has no response data for {domain}.{service}, which the app called with return_response=True. "
        f'Supply it with harness.api.set_outcome("call_service", {{...}}, domain="{domain}", service="{service}"), '
        "with {} as the data if the app ignores the response. A newer matching outcome that gives no data, such as "
        "None or a function that returns None, hides an older one that does."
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

    ``set_outcome`` makes a write fail, return service data or run a function of the test's, while still recording it.

    Reads see the states and helpers the test seeded. ``set_state`` and ``delete_entity`` change what later reads
    return and send the ``state_changed`` event Home Assistant would, so the app's handlers for it run; a write that
    changes nothing sends none. A service call changes no state. One that asks for a response raises
    ``NotImplementedError`` until ``set_outcome`` supplies the data.

    Needs a harness root, which holds the states: ``AppTestHarness`` builds one for its app.

    Mock only the reads it can't answer. A write replaced with a mock records nothing, and neither do the methods that
    call it: with ``call_service`` mocked, the app's ``turn_on`` calls reach that mock instead.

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
        self._outcomes = OutcomeRules()
        self.calls = []
        self.notify_services = []
        self.helper_store = HelperStore()

    def clear_calls(self) -> None:
        """Forget the recorded calls, so a test can assert on its next phase alone.

        Everything the test arranged stays: entity states, helpers, notifier names and outcomes, including how much of
        a list of outcomes is used up. A list saved from ``calls`` earlier keeps its contents.
        """
        self.calls = []

    def set_outcome(self, method: str, outcome: WriteOutcome | list[Any], /, **kwargs: Any) -> None:
        """Choose what the app's matching writes do. They are still recorded.

        The outcome is applied where the real ``Api`` would send the write, after any read the write does first. A
        write that fails changes no state or helper. When several outcomes match a call, the newest one applies.

        Args:
            method: An ``Api`` write method or a helper write such as ``create_input_boolean``, as for
                :meth:`get_calls`. ``turn_on`` also covers a ``call_service`` call to a ``turn_on`` service.
            outcome: What every matching call does:

                - An exception, or an exception class, is raised. A call the app doesn't wait for (``call_service``
                  and its shortcuts, without ``wait_for_ack`` or ``return_response``) can't raise
                  ``CommandRejectedError`` or ``OutcomeUnknownError`` in production, so the fake logs a warning instead.
                - A mapping is the ``response`` of a ``call_service`` call that asks for one, and is ignored by a call
                  that doesn't.
                - A function, plain or ``async``, is called with the recorded :class:`ApiCall`. It can raise, return
                  a mapping, or return None for the normal answer.
                - None is the normal answer. Use it to cancel an earlier outcome. A call that asks for a response has
                  no normal answer and raises ``NotImplementedError``.

                A list gives one outcome to each matching call in turn, and then no longer applies.
            **kwargs: Arguments a call must have to match, compared as in :meth:`assert_called`.

        Raises:
            TypeError: If the outcome is something else, a mapping for a write that returns no service data, a
                mapping holding a value JSON can't carry, an exception class that needs arguments, or a function
                that can't take the call as its one argument.
            ValueError: If the method, an argument or an id can never match a recorded call.

        Example::

            api.set_outcome("turn_off", CommandNotSentError("down"), entity_id="light.porch")
            api.set_outcome("call_service", {"events": []}, domain="calendar", service="get_events")
            api.set_outcome("call_service", [None, CommandNotSentError("down")])  # only the second call fails
        """
        self._outcomes.add(method, outcome, kwargs)

    async def send_write(
        self,
        write: ApiWrite,
        *,
        prepare: "Callable[[], Awaitable[WireRequest]] | None" = None,
        on_rejected: "Callable[[CommandRejectedError, WsRequest], Exception] | None" = None,
    ) -> Any:
        """Record the write, then send it as production does. A write that then fails stays recorded."""
        call = call_from_write(write)
        self.calls.append(call)
        pending = PendingOutcome(call, self._outcomes.pick(call))

        async def prepare_then_hand_over() -> "WireRequest":
            assert prepare is not None
            request = await prepare()
            SENDING_OUTCOME.set(pending)
            return request

        try:
            if prepare is None:
                SENDING_OUTCOME.set(pending)
                return await super().send_write(write, on_rejected=on_rejected)
            return await super().send_write(write, prepare=prepare_then_hand_over, on_rejected=on_rejected)
        finally:
            SENDING_OUTCOME.set(None)

    async def _apply_outcome(self) -> dict[str, Any] | None:
        """Carry out the outcome of the write being sent.

        Returns:
            The response data a test supplied, or None when the write gets its normal answer.

        Raises:
            Exception: Whatever the outcome raises. A ``TypeError`` for a value an outcome function can't return also
                fails the test at the block's exit, in case the app catches it.
        """
        pending = SENDING_OUTCOME.get()
        if pending is None:
            return None
        SENDING_OUTCOME.set(None)
        result = await run_outcome(pending)
        try:
            return check_result(pending.call, result)
        except TypeError as exc:
            self.hassette.report_failure(self, exc)
            raise

    async def ws_send_and_wait(
        self, *, retry_on_timeout: bool = True, record: "ApiWriteHandle | None" = None, **data: Any
    ) -> Any:
        """Answer a WebSocket message, or raise ``NotImplementedError``.

        A service call that asks for response data nobody supplied also fails the test at the block's exit, in case the
        app catches the error.

        Raises:
            TypeError: If the message holds a value JSON can't encode, as when the real transport sends it.
        """
        require_json_encodable(data)
        response = await self._apply_outcome()
        message_type = str(data.pop("type", None))
        if message_type == "get_states":
            return self._states.all()
        if message_type == "call_service":
            if data.get("return_response") and response is None:
                error = unanswered_response(data["domain"], data["service"])
                self.hassette.report_failure(self, error)
                raise error
            return {"context": {"id": None, "parent_id": None, "user_id": None}, "response": response or {}}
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

        An error that would arrive with Home Assistant's reply is only logged, since nobody waits for the reply.

        Raises:
            TypeError: If the message holds a value JSON can't encode, as when the real transport sends it.
        """
        require_json_encodable(data)
        if data.get("type") != "call_service":
            raise unanswered(f"the WebSocket message {data.get('type')!r}")
        try:
            await self._apply_outcome()
        except (CommandRejectedError, OutcomeUnknownError) as exc:
            self.logger.warning(
                "%s.%s failed with %s (%s), but the app didn't wait for Home Assistant's reply, so the error wasn't "
                "raised. The app needs wait_for_ack=True to see it.",
                data["domain"],
                data["service"],
                type(exc).__name__,
                exc,
            )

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
        await self._apply_outcome()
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
