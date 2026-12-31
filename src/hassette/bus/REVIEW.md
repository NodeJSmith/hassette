# REVIEW.md — bus/

## Natural Key Consistency
The natural key `(app_key, instance_name, name, topic)` is defined in
`_listener_natural_key()` in `src/hassette/bus/listener_registry.py`, matches the SQL unique
index in `src/hassette/migrations_sql/018.sql`, is replicated in the
upsert `LISTENER_UPSERT_SQL` in `src/hassette/core/database/telemetry/insert_params.py`, and
is the id-map key built by `listener_key()` in `src/hassette/core/registration_ids.py`
(stored values: `stored_instance_name()` applies there too). When any of these four
definitions changes, do the other three still match?

## Removal Path Parity
`Bus.remove_listener()` and the `_on_listener_removed()` callback in
`src/hassette/bus/listener_registry.py` both queue the `mark_listener_cancelled` row write, guarded
by the identity check `_registered_listeners.get(natural_key) is listener` (which
`remove_all_listeners`' pre-clear makes fail) to avoid double-writes. Does a concurrent once-fire during
shutdown still produce exactly one `removed_at`/`retired_at` write per listener?

## Guard Release on Cancel
`Listener.cancel()` in `src/hassette/bus/listeners.py` releases the guard synchronously through
`invoker.release_guard()`, which cancels the in-flight handler even when the handler itself called
`cancel()`. Does any change defer the release, or leave a dispatch task that `DispatchTracker` counts
parked: a queued trigger's, which the release resolves through `pending_done`; a `restart` trigger's that is
waiting for the previous run to unwind, which the release wakes; or the cancelled run's,
which its own task's done-callback resolves?

## Backpressure vs Execution Mode Telemetry
`backpressure` gates on `DispatchSlots.full` in
`src/hassette/core/bus_service.py`, while `mode` gates inside
`HandlerInvoker.dispatch()` in `src/hassette/bus/invoker.py`. A `DROP_NEWEST`
listener in `queued` mode has two independent drop paths. Do `backpressure_dropped`
and `guard.dropped` counters both appear in `wire/src/hassette_wire/`'s
`ListenerSummary`, or does one path lose its telemetry?

## Duration Hold Predicate Consistency
`EntityWatch.hold_predicate` in `src/hassette/bus/listeners.py` is built from
`hold_preds` by including `changed_to` predicates but excluding transition
predicates (`StateFrom`, `StateDidChange`). Does
`src/hassette/bus/duration_timer.py`'s cancel-event evaluation use this same
predicate set, or does it re-evaluate with a different subset?

## Near-Miss Drop-Site Coverage
Every place an event reaches an app listener and its handler doesn't run reports a
near-miss with `Delivery.drop` (`src/hassette/bus/delivery.py`) on the delivery that
carries that event (filter, rate limiter, mode guard, once guard, backpressure,
duration hold). Does a new drop path take the delivery it was handed rather than
rebuilding a report from a listener, an event and a synthetic flag, and when it reports
a different event (a superseded debounce, a hold's recheck or cancelling event), does
it build a delivery with that event's own synthetic flag? Is a new filter a
registration method builds classified correctly as scope (not recorded) or as a
caller's filter (recorded) in `Listener.create`'s `scope=`?
