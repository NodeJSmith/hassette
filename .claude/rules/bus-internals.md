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

A `Delivery` (`src/hassette/bus/delivery.py`) is one event reaching one listener: listener, event, topic, and whether the event was built from the cached state. It's created where an event reaches a listener (`BusService._match_listeners`, `DurationHoldManager.immediate_fire_task`, a hold's recheck or cancel listener), and every later step takes it rather than a separate event and synthetic flag. `Delivery.invoke` runs the handler through the executor; `Delivery.drop(reason)` records a near-miss through the listener's reporter, read at drop time.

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
