---
paths:
  - "src/hassette/bus/**"
---

# Bus — Internals

## Module layout

`Bus` (`bus.py`) inherits its registration and removal methods from mixins in sibling modules. The tools that read `Bus`'s source name each module, and mostly pass silently when one is missing. When adding a mixin, update `bus_sources` in `codegen/src/hassette_codegen/sync_facade/generic.py`, `TARGET_FILES` in `tools/check_registration_signatures.py`, `EXTRA_PAGE_IDENTIFIERS` in `tools/docs/gen_ref_pages.py`, and the `generate_bus_sync_facade` and `check-registration-signatures` file patterns in `prek.toml`. Tests that list `Bus`'s methods use `own_members` (`tests/unit/conftest.py`), since `vars(Bus)` leaves out the mixins.

## Listener structure

The internal `Listener` dataclass composes four sub-structs:

- `ListenerIdentity` — ownership/telemetry fields
- `ListenerOptions` — behavioral timing parameters
- `HandlerInvoker` — handler invocation, dispatch, rate limiting
- `EntityWatch` — the entity a listener tracks (from `on_state_change`/`on_attribute_change`), plus its duration hold and timer lifecycle

## Deliveries

A `Delivery` (`src/hassette/bus/delivery.py`) is one event reaching one listener: listener, event, topic, and whether the event was built from the cached state. It's created where an event reaches a listener (`BusService._match_listeners`, `DurationHoldManager.immediate_fire_task`, a hold's recheck or cancel listener), and every later step takes it rather than a separate event and synthetic flag. Every dispatch goes through `Delivery.dispatch`, never `HandlerInvoker.dispatch` directly, because it also removes a used-up `once` listener. `Delivery.invoke` runs the handler through the executor; `Delivery.drop(reason)` records a near-miss through the listener's reporter, read at drop time.

## Dispatch slots

`DispatchSlots` (`src/hassette/dispatch_slots.py`) limits how many handlers run at once (`max_concurrent_dispatches`). Acquiring a slot blocks the dispatch loop, so anything that keeps a slot while it waits for an event can block that event.

- A waiting delivery gives its slot up: `Bus.wait_for` does it through `without_dispatch_slot()`, and `run_through_guard` does it until a trigger's run starts, since `queued` and `restart` triggers can wait behind a running one. A new way for a handler to wait on another event must do the same.
- A `wait_for` in a task the handler started gives the slot up even while the handler keeps working. Counting that handler would block the event again as soon as it awaits the task.
- A slot is taken back without waiting, so the count can exceed the limit. Making it wait could hold a handler past its own timeout, or for good.
- A sync handler in `wait_for` gives its slot up but keeps its worker thread, so enough of them can still stall dispatch.
- The slot travels in the `CURRENT_DISPATCH_SLOT` context variable. `HandlerInvoker.run_with_mode` sets it again inside each run, because a queued run starts in the previous run's context. A framework spawn that can run in a handler's context but starts someone else's run clears it (the immediate fire, a manually submitted job).

## Debounces and holds

`BusTimer` (`src/hassette/bus/bus_timer.py`) is the one wait behind `debounce=` (`RateLimiter`) and `duration=` (`DurationTimer`). It sleeps on elapsed time of the instance clock (`Clock.sleep_until_monotonic`), so a system clock step never fires one early, and a harness moves it with `advance_time`.

- Everything a listener runs later (its hold, immediate fire, hold cancel listener) runs in its own `invoker.task_bucket`, so it stops with its owner. Don't spawn listener work in `BusService`'s bucket.
- What an app has waiting is read from its listeners (`BusService.waiting_timers`), and what it has running is its `Bus` bucket minus those (`BusService.running_work`). There is no separate record to keep in step, so a removed listener must never arm a timer (`DurationHoldManager.start_duration_timer` and `RateLimiter.call` both refuse).
- A waiting timer isn't counted as dispatch. Once it fires, `DispatchTracker` counts it until its run ends, even if the listener is removed meanwhile.

## Registration

Registration is synchronous: every `Bus` registration method is a plain call that returns its `Subscription`. `sub.listener.db_id` is set before it returns, but the row isn't written yet.

- `CommandExecutor.register_listener` allocates the id in memory from `RegistrationIds` (`src/hassette/core/registration_ids.py`), so no read-back from the database is involved. That is safe only because this process is `hassette.db`'s single writer.
- The row upsert is queued on the `hassette.db` write queue with `enqueue_never_drop()`, so rows land in call order and a full queue never drops one. A failed write is reported and the registration stands.
- With no write queue (not started, or torn down), the id is still allocated and only the row write is skipped; each skipped write is reported (no deduplication). A registered listener never has a `None` `db_id`; `None` means not yet registered.
- Anything new that registers listeners must stay synchronous from a loop call; threads reach it through the facades' thread hop, never by awaiting. A direct call from another thread raises (`TaskBucket.require_loop_thread`).

`name=` is required on `on_state_change`, `on_attribute_change`, `on_call_service`, and `on` — omitting it raises `TypeError`; an empty string raises `ListenerNameRequiredError` at call time. `wait_for` is the exception: its `name` is optional and auto-generated when omitted.

## `wait_for`

`wait_for(topic, *, where=None, timeout, name=None) -> AnyEvent` suspends the caller until a matching event is dispatched and returns that event directly — no handler, no `Subscription` to manage. It only matches events dispatched after the call is awaited (pre-existing state never resolves it), raises `asyncio.TimeoutError` on expiry and `CancelledError` on shutdown/cancellation, and composes with `call_service` via the arm-before-fire pattern documented in `docs/pages/core-concepts/bus/methods.md`.

## Parameter injection

`HandlerInvoker.create()` builds a `ParameterInjector` from the handler's actual signature (`get_typed_signature`) and injects only the parameters the handler declares.
