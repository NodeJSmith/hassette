# Debug a Failing Handler

Three things go wrong with handlers: they don't fire, they fire but error, or they fire too often. The web UI shows which is happening and why.

## Quick Diagnosis

| Symptom | Check | What to look for |
|---|---|---|
| Handler never fires | The app's page | No line for the handler, or a line that says **No runs** |
| Handler fires but errors | The app's page | The headline names it, and its run shows the traceback |
| Handler fires too often | The app's page | A long list of runs in Activity |

## Common Causes

**Missing `name=` on subscription.** `Bus` registration raises `TypeError` if `name=` is omitted, or [`ListenerNameRequiredError`][hassette.exceptions.ListenerNameRequiredError] if it is empty. The app's page has no line for the handler. Add `name="descriptive_name"` to the `bus.on_state_change()` call. See [handler registration](../core-concepts/bus/handlers.md) for the full signature.

**Wrong entity pattern.** The handler is registered for `"light.kitchen"` but the entity is `"light.kitchen_ceiling"`. The handler's line says **No runs**. The trigger under its name shows devices by their Home Assistant names, or by entity id when Hassette has no name for them. A bare id can therefore mean the entity doesn't exist. [Pick the line](#reading-an-apps-page) to see every device, use **View code** to check the id in the registration, then correct it in the source.

**`changed_to` literal doesn't fit the state.** Home Assistant state values are strings. Bool and number literals are coerced first, so `changed_to=True` matches `"on"`, but only boolean-like strings (`on/off`, `true/false`, `yes/no`, `1/0`) coerce. On an entity reporting `"open"` or `"home"`, `changed_to=True` never matches. Use the exact state string. See [literal coercion](../core-concepts/bus/predicate-reference.md#literal-coercion).

**DI annotation mismatch.** A handler annotated with the wrong state type raises [`DependencyResolutionError`][hassette.exceptions.DependencyResolutionError] at invocation time. The failed run shows the exception class, the message and the traceback. Check the parameter annotation against the entity's domain and see [dependency injection](../core-concepts/bus/dependency-injection.md) for the available types.

**Domain excluded.** If the entity's domain appears in `bus_excluded_domains`, Hassette drops all events for that domain before they reach any handler. The handler exists and registers cleanly, but invocations never arrive. Check `bus_excluded_domains` (and `bus_excluded_entities`) in your `hassette.toml` and remove the domain if the exclusion is unintentional. [Event Filtering](../core-concepts/configuration/index.md#event-filtering) shows where these settings go.

**Handler fires too often.** A noisy entity fires the handler on every update, and its runs fill Activity. [Picking the handler](#reading-an-apps-page) shows whether `debounce` or `throttle` is set. If neither is, add one to the registration. `debounce=` waits until events go quiet, then runs once. `throttle=` runs at most once per interval and drops the rest. See [shared parameters](../core-concepts/bus/methods.md#shared-parameters) for both. To skip events the handler doesn't need, narrow the registration with `changed_to=` or a `where=` predicate. [Filtering & Predicates](../core-concepts/bus/filtering.md) covers both options.

## Reading an App's Page

Open the app from the Apps page, or press Ctrl+K (Cmd+K on macOS) and type the handler's name. The **Activity** tab opens first.

![An app's page](../../_static/web_ui_app_detail_overview.png)

The headline says what's wrong: an app that didn't start, else the latest failed run, else the latest refused call. When there's none of these in the time range, it says so and names what ran last.

The time range in the top bar covers the headline, the counts and Activity. **Since restart**, the default, covers only the time since Hassette last started. If that was less than a week ago, select **7d** to see further back. A handler that last ran before the range says **No runs**.

Under the headline, each handler and scheduled job has one line: its name, what triggers it in plain words, and how it's doing in the time range. A job also shows its next run. A method registered more than once, for several devices for example, still has one line. An app with [several instances](manage-apps.md#multi-instance-apps) has one line for all of them.

Click a line to pick it. The line opens, and Activity narrows to that handler. The open line shows:

- every device or event it listens to, with the filters on each
- the file and line that registered it, and **View code** to open the Code tab there
- options that change when it runs, such as `debounce` or `throttle`, and any triggers skipped because it was already running
- for a job, its next run and a **Run now** button

![A picked handler](../../_static/web_ui_app_detail_handlers.png)

### Activity

Activity lists runs, newest first and split by day, with Hassette restarts in between. Three controls narrow it:

- **Handler** shows one handler or job.
- **Show** picks what happened: failed, timed out, call refused, made calls, made no calls, did not pass filter, cancelled or skipped, or restarts. Pick more than one to see any of them.
- **Search** matches handler names, errors, triggers, calls and log lines.

A run of a job that repeats on an interval is routine when it succeeded, had no call refused and wasn't started by hand. Those aren't listed, so a timer that fires every few seconds doesn't bury the rest. A line above the list counts them, and each count lists them. Picking a handler, using **Show** or searching lists them too.

A run's row shows its trigger and how many calls it made. [Opening it](execution-detail.md) shows the calls, the logs and any traceback.

### Run a Job Now

**Run now** on an open job line submits the job outside its schedule. A 409 response (code `job_not_registered`) usually means the job has no live registration. It was never registered, or it was removed since the page loaded (`Job.remove()`, `Scheduler.remove_job()`/`remove_group()`, owner shutdown, or `if_exists="replace"`). The same response appears when the app is stopping or its scheduler isn't running. It does not mean the job is busy: a job already running under an [execution mode](../core-concepts/scheduler/execution-modes.md) such as `single`, or with its `queued` backlog full, still accepts the submission.

Acceptance doesn't guarantee the job ran, since `single` mode and a full `queued` cap can still suppress or drop it. A message says "Execution recorded" when the run appears, or "No execution recorded" if none appears within a few seconds. The new run's trigger reads "Started by hand".

## Related Pages

- [Web UI overview](index.md): navigation, layout, and top bar controls
- [Manage Apps](manage-apps.md): start, stop and reload apps
- [Execution Detail](execution-detail.md): the trigger, calls, logs and traceback of one run
- [Logs](logs.md): every log line, with search and filters
- [`Bus` handlers](../core-concepts/bus/handlers.md): handler registration, `name=` requirement, and options
- [Dependency injection](../core-concepts/bus/dependency-injection.md): DI annotation reference
