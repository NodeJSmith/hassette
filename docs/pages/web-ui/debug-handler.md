# Debug a Failing Handler

Three things go wrong with handlers: they don't fire, they fire but error, or they fire too often. The web UI shows which is happening and why.

## Quick Diagnosis

| Symptom | Check | What to look for |
|---|---|---|
| Handler never fires | Handlers page (sidebar > Handlers) | Missing from list, or zero invocations |
| Handler fires but errors | App detail > Handlers tab | Error count > 0, error details |
| Handler fires too often | App detail > Handlers tab | High invocation count, check predicate or debounce |

## Common Causes

**Missing `name=` on subscription.** `Bus` registration raises `TypeError` if `name=` is omitted, or [`ListenerNameRequiredError`][hassette.exceptions.ListenerNameRequiredError] if it is empty. The handler never appears in the Handlers page. Add `name="descriptive_name"` to the `bus.on_state_change()` call. See [handler registration](../core-concepts/bus/handlers.md) for the full signature.

**Wrong entity pattern.** The handler is registered for `"light.kitchen"` but the entity is `"light.kitchen_ceiling"`. The handler exists in the Handlers page but shows zero invocations. Check the listener's trigger column for the exact pattern that was registered, then correct it in the source.

**`changed_to` literal doesn't fit the state.** Home Assistant state values are strings. Bool and number literals are coerced first, so `changed_to=True` matches `"on"`, but only boolean-like strings (`on/off`, `true/false`, `yes/no`, `1/0`) coerce. On an entity reporting `"open"` or `"home"`, `changed_to=True` never matches. Use the exact state string. See [literal coercion](../core-concepts/bus/predicate-reference.md#literal-coercion).

**DI annotation mismatch.** A handler annotated with the wrong state type raises [`DependencyResolutionError`][hassette.exceptions.DependencyResolutionError] at invocation time. The error banner in the handler detail panel shows the exception class and message. Check the parameter annotation against the entity's domain and see [dependency injection](../core-concepts/bus/dependency-injection.md) for the available types.

**Domain excluded.** If the entity's domain appears in `bus_excluded_domains`, Hassette drops all events for that domain before they reach any handler. The handler exists and registers cleanly, but invocations never arrive. Check `bus_excluded_domains` (and `bus_excluded_entities`) in your `hassette.toml` and remove the domain if the exclusion is unintentional. [Event Filtering](../core-concepts/configuration/index.md#event-filtering) shows where these settings go.

**Handler fires too often.** A noisy entity fires the handler on every update, and the Runs count climbs. The modifier chips in the [handler detail panel](#drilling-into-handler-history) show whether `debounce` or `throttle` is set. If neither is, add one to the registration. `debounce=` waits until events go quiet, then runs once. `throttle=` runs at most once per interval and drops the rest. See [shared parameters](../core-concepts/bus/methods.md#shared-parameters) for both. To skip events the handler doesn't need, narrow the registration with `changed_to=` or a `where=` predicate. [Filtering & Predicates](../core-concepts/bus/filtering.md) covers both options.

## Using the Handlers Page

![Handlers page](../../_static/web_ui_handlers.png)

Open **Handlers** in the sidebar. The page shows every registered event handler and scheduled job across all your apps in one table.

Find your handler by searching the name box or filtering by app with the **App** column dropdown. The table shows:

- **Runs**: total invocations in the current time window. Zero means the handler has never fired, or the time window is too narrow.
- **Failed**: count of invocations that raised an unhandled exception. Shown in red when non-zero.
- **err %**: failed divided by runs, as a percentage.

Rows with any failure are highlighted in red. Click the handler name to go straight to the handler detail in the app's Handlers tab.

The time window for all counts comes from the preset selector in the status bar. If you see zero runs for a handler you expect to have fired, select **7d**, the widest preset the UI offers. A handler that last fired more than 7 days ago still shows zero runs. **Since restart**, the default, covers only the time since Hassette last started. After a recent restart, it hides older invocations.

## Drilling into Handler History

Open the app from the sidebar, then select the **Handlers** tab. The left panel lists every handler and job for this app. The right panel shows detail for the selected item.

![Handler detail panel](../../_static/web_ui_app_detail_handlers.png)

Select your handler. The detail panel shows:

- **Registration source**: the exact `bus.on_state_change()` call Hassette recorded when the handler was registered, including the entity pattern and any options.
- **Modifier chips**: the handler's mode is always shown, along with any behavioral options in effect: `debounce`, `throttle`, `once`, `immediate`, `duration`, or `backpressure`.
- **Source location**: the file path and line number of the call that registered the handler. Click **view in code →** to open the Code tab at that line.
- **Error banner**: appears when the handler has at least one failure. Shows the exception class, the full message, and a **show traceback** toggle that expands the Python traceback inline.
![Handler error banner](../../_static/web_ui_detail_handler_error.png)
- **Stats grid**: calls, failed, error rate, average duration, and conditional counters (timed out, cancelled, thread leaked, suppressed, dropped) when non-zero.
- **Invocations table**: the 50 most recent invocations, each with a status indicator, timestamp, duration, and execution ID. An execution ID identifies one run of the handler; it opens that run's detail page and filters the Logs page to that run. The table updates in real time.

A gray ring on a handler in the left panel means it has never been invoked. A red square means at least one invocation has failed or timed out.

The detail panel adds a **Run Now** button when a scheduled job is selected instead of a handler. The button submits the job for immediate execution, outside its normal schedule. It shows a spinner while the request is in flight, then stays disabled until the request completes — a second click can't fire a duplicate execution. A 409 response (code `job_not_registered`) usually means the job has no live registration. It was never registered, or it was removed since the page loaded (`Job.remove()`, `Scheduler.remove_job()`/`remove_group()`, owner shutdown, or `if_exists="replace"`). The same response appears when the app is stopping or its scheduler isn't running. It does not mean the job is busy: a job already running under an [execution mode](../core-concepts/scheduler/execution-modes.md) such as `single`, or with its `queued` backlog full, still accepts the submission with 202.

Because acceptance doesn't guarantee the invocation actually ran — `single` mode and a full `queued` cap can still suppress or drop it, silently and after the fact — the button watches for a matching execution record after submission. A success toast ("Execution recorded") confirms one appeared; a "No execution recorded" toast appears if none shows up within a few seconds. Suppressed and dropped invocations never produce an execution record, so the timeout is the only signal for those outcomes.

The execution history updates with the new run over the WebSocket connection — no refresh needed. A manually triggered row carries a **manual** badge next to its status. The badge sets it apart from a scheduled fire at a glance.

![Manual trigger badge in execution history](../../_static/web_ui_manual_trigger_badge.png)

## Tracing a Single Execution

Click a row in the invocations table. Hassette opens the [execution detail page](execution-detail.md) for that run: status, duration, trigger info, and — for a failure — the full traceback. An inline log table shows every line the execution emitted.

A **View all logs** link on the execution detail page opens the [Logs page](logs.md) filtered to the same execution ID, for cross-referencing against nearby framework or app activity.

## Related Pages

- [Web UI overview](index.md): navigation, layout, and status bar controls
- [Manage Apps](manage-apps.md): app health, start/stop/reload, and status badges
- [Execution Detail](execution-detail.md): status, traceback, and logs for a single run
- [Logs](logs.md): full log view with execution ID filtering
- [`Bus` handlers](../core-concepts/bus/handlers.md): handler registration, `name=` requirement, and options
- [Dependency injection](../core-concepts/bus/dependency-injection.md): DI annotation reference
