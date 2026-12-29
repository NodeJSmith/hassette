# Design: Last Useful Run and Refused Calls on the App Grid

**Date:** 2026-12-29
**Status:** built
**Mode:** sketch
**Issues:** #5231, #2897
**Prior art:** design/research/2026-12-29-last-useful-run/prior-art.md

## Summary

The approved Apps page (`design/context.md`, Target Direction; mock-up in `design/research/2026-12-28-ui-direction/`) gives each app one row describing a run: what set it off, and what it asked Home Assistant to do. It lists apps with a failure or a refused call first, naming the handler and the instance. `GET /api/telemetry/app-grid` serves failure counts and the last error, but no run, refused call or handler name. This change adds each app's **newest run** and its **last action**, and its refused calls. D1 says how the page uses the two runs. Building the page is #5232 and out of scope, as is any new CLI output.

**Terms**
- **Call:** a row in `api_writes`, one named `Api` write sent to Home Assistant. A service call that only fetches data, such as `weather.get_forecasts`, is one too, because the row doesn't say which it was.
- **Refused call:** a call whose outcome is `rejected`, `connection_lost`, `unresolved` or `not_sent`. `pending` and `success` aren't.
- **Failed run:** an execution with status `error` or `timed_out`.
- **Newest run:** the app's most recent execution, whatever caused it and however it ended, except `skipped`, which never ran, and a run of the listener `bus.wait_for` adds to catch its event, which is Hassette's own, unless that run failed.
- **Last action:** the app's most recent execution that counts as an action (D3). For both, "most recent" means the one that started last. Neither this nor the newest run can be a run that's still going, because Hassette records a run only when it ends.

**Where each piece lives**
- **Wire models:** `wire/src/hassette_wire/telemetry.py`. `AppActivity` gains `newest_run`, `last_action` (D1, D4) and `refused_calls` (D5). `AppRunResult` holds `run: AppRun | None`, the shape of both run parts (D4). `RefusedCalls` holds `count`, `latest` (a `RefusedCall`: the `ApiWrite` and its `HandlerRef`, if known) and `instances` (D5). `LastError` gains `handler`, and `LastErrorResult` gains `failed_instances`, since that list covers every failure in the window (D5). Each field added to an existing model defaults to `None`, never to an empty list or zero, because an older server doesn't send it. `HandlerRef` (renamed from `BlockingHandlerRef`, staying in `wire/src/hassette_wire/blocking.py`, which `telemetry.py` imports it from) says which handler or job was responsible everywhere (D7). The docstrings that say everything covers the grid's window (`AppActivity`, `AppGridEntry.activity` and `AppGridResponse.since`) are reworded, since the two runs don't.
- **Queries:** new methods beside `get_per_app_last_errors` in `src/hassette/core/database/telemetry/execution_queries.py`. If that file nears house-lint's line limit, they go in a new mixin module next to it.
- **Route:** more enrichments in `app_grid` and `GridEnrichments` (`src/hassette/web/routes/telemetry.py`), which already turn a failed query into a `None` part and one summary warning.
- **Frontend:** regenerated types and the new parts in `ACTIVITY_PART_KEYS` (`frontend/src/utils/app-data.ts`), plus the test factories that build an `AppActivity`.
- **Docs:** `docs/pages/cli/commands.md`, which lists the grid's parts. No command or column is added, but `hassette app --json` and `hassette dashboard --json` print the rows whole, so they gain the new parts. `docs/pages/operating/upgrading.md` gets an entry for D7's rename and changed value. `design/context.md` (Target Direction, Apps) changes to D1's two views and groups, and drops its rules about recent runs, startup runs and timer-only apps, since #5232 is built from it. Its "Both pages" rule about the time range gets an exception for Apps: the range covers the headline and the apps that need a look, while each app's run shows whatever the range, with its date. The mock-up gets the switch when #5232 starts, for the user's approval before that page is built.
- **Issue:** #5231's acceptance criteria change to match D1, including the one about startup runs, which goes. #2897's fix and criteria change to a `HandlerRef` (D5, D7), in place of its `source_id` and `source_kind`.

**Two PRs, one build:** D7's rename ships first as its own breaking change (`refactor!` with a `BREAKING CHANGE:` footer), so its changelog line stands alone. The wire and client compatibility checks list what they accept in `tools/wire_compat_ignore.txt` and `tools/client_compat_ignore.txt`. The grid data follows, and closes both issues.

**For the critics: where this departs from comparable projects.** The user is wary of these and wants each one tested. No project read for the brief offers a last-action view (D1) or counts refused calls per item (D5). Home Assistant and n8n keep an item's last time after its history is pruned, and this doesn't (D6). Home Assistant, Airflow and Prefect show a run once it starts, and this waits until it ends (Terms). A departure likely to mislead someone reading the page is a finding.

## Posture

- **Failure handling:** a part whose query fails is `None` and the grid still answers 200, as its other parts do. No retries.
- **Compatibility:** additive, with one deliberate break: D7's rename. New wire fields are optional with defaults.
- **Scope:** what the Apps page shows. No CLI output, no page changes, no new options for app authors.
- **Rollout:** ships directly. No migration or flag.
- **Hardening:** project defaults. Computed on read with indexed lookups; no cache and no new index.
- **No guessing:** Hassette never infers that a run is unimportant from its trigger, timing or call count. It reports what's recorded, and the reader picks the view.
- **Altitude:** `build`; one session builds it.

## Decisions

### D1: Which run does an app's row describe?

**Situation:** an app's newest run is often not the one worth showing. A door handler can run ten times and decide to do nothing, after the one time it turned the lights on. But a row that shows an older run on purpose needs a rule the reader has to know, and Home Assistant users have twice reported its version of that rule as a bug. Of 59 apps downstream, 35 made a call or failed in the 30 days of kept history, 20 ran but did neither, and 4 had no runs. For 19 of the 35, the last action isn't the newest run.

**Deciding factor:** the reader can tell what the row shows from its label, with no hidden rule.

**Options:**
- **A:** Send both the newest run and the last action. The page has a switch between "Last action", the default, and "Most recent run". The last-action view lists apps that acted by when that run started, then apps that only ran, then apps with no runs recorded.
- **B:** One run per app, chosen by a rule: the newest from the last 7 days that failed or made a call, then the newest.
- **C:** One run per app: always the newest.

| | A | B | C |
|---|---|---|---|
| Rules a reader has to know | None; the label says it | A 7-day preference and a fallback | None |
| Acted Thu, idle Sat | Both, one per view | Thu | Sat |
| Timers that do nothing | Out of the way in the default view, first in the other | First unless marked somehow | First |
| Runs caused by a restart | In the default view only when they acted | Need their own handling | First after every restart |
| Page controls | One switch | None | None |
| What peers do | Dagster shows the latest check beside the latest run. No peer has this switch | No peer found | Airflow, Dagster and Prefect |

**Recommendation:** A, because it replaces a rule the page would have to explain with a choice it can label. Both runs ignore the grid's time range.
**Pick B instead if** the page can't afford another control. **Pick C instead if** a last-action view turns out not to be used.
**Reversibility:** easy to add to; moderate to remove a field once released
**Ratified:** Chose sending both runs with a switch on the page, defaulting to the last action, over one run picked by a rule or always the newest, so the label explains the row, accepting one more control on the approved page and a changed bottom group. This was the user's own idea during the challenge, and it replaced an earlier ratified 7-day rule.

### D2: Can an app's author mark a job as upkeep?

**Situation:** before D1 took this shape, a `routine=True` option on jobs was going to keep upkeep runs out of the list. In the last-action view, a job that does nothing is already out of the way. What's left is about 5 of 59 apps downstream whose timers make calls all day, so they stay near the top.

**Deciding factor:** no permanent public option without a need the page can't meet by itself.

**Options:**
- **A:** Leave it out. Revisit if busy timers prove annoying on the real page.
- **B:** Add the option now.
- **C:** Hassette infers it from timing and call counts.

| | A | B | C |
|---|---|---|---|
| New things an author has to learn | None | One option | A hidden rule |
| Busy timers near the top of the default view | About 5 apps | Only until marked | None |
| Cost | None | A public option on every job method, a migration, and a name that's hard to change | Rules to explain on the page |
| What peers do | Airflow, Dagster and Prefect have nothing like it | Home Assistant's `entity_category` is close | No peer found |

**Recommendation:** A. If it comes back, it needs another name: a "routine" is a person's main automation in Alexa and Google Home, and in Hassette's own examples.
**Pick B instead if** those apps get in the way once the page is in use. **Pick C** only if authors can't be expected to mark anything; the user ruled out guessing.
**Reversibility:** easy (it can be added later)
**Ratified:** Chose to leave the option out over adding it now or inferring it, since the two views do nearly all of its work, accepting that apps whose timers act all day stay near the top.

### D3: What counts as an action?

**Situation:** the last-action view needs one definition that fits on its label.

**Deciding factor:** it did something, or it tried and broke.

**Recommendation:** a run counts when it made at least one call, whatever the call's outcome, or when it failed. What caused the run doesn't matter, so a run after a restart that turns on a light counts. How it ended doesn't matter either, so a run cancelled after making a call counts. A run that acted only in ways Hassette doesn't record, such as its own web request, doesn't. Neither does a call made outside a run, in `on_initialize` or a task started there, because it has no run to show.
**Pick "calls only" instead if** failures belong only in the page's top section. **Pick counting calls made outside a run too instead if** apps that work mainly from setup code should be listed by what they did.
**Reversibility:** easy (computed on read)
**Ratified:** Chose "made a call or failed" over calls alone, so a failure outside the selected time range still shows, accepting that work done outside Home Assistant doesn't count. Kept it to runs over also counting calls made outside one, so a restart doesn't reorder the list, accepting that an app that calls only from its setup code shows no runs, that the lookup slows down with a very large number of failed runs or calls made outside a run, and that a clock set back during a run can hide the last action until the app's next call.

### D4: What does the grid say about each run?

**Situation:** the row needs when it ran, how it ended, what set it off, and what it asked for ("Asked for light.turn_on on Porch light, plus 2 others"). Hassette already has models for the parts: `ExecutionTrigger` for the event, `ApiWrite` for a call, and `Execution` for a whole run, traceback included. `Execution` names neither the handler, the instance nor a job's schedule.

**Deciding factor:** the row can be drawn without another request, reusing the shapes a run is already described in.

**Options:**
- **A:** A summary: identity, times, status, the cause, the first call, and counts of calls and refused calls.
- **B:** The existing `Execution` and its calls as `ApiWrite`s, up to a cap, in a small wrapper that adds what they lack: the handler or job and its instance (`HandlerRef`, D7), and a job's trigger type and label.
- **C:** Just the `execution_id`, and the page fetches each run.

| | A | B | C |
|---|---|---|---|
| Requests to draw 60 rows | 1 | 1 | About 60 |
| Added to one response downstream | Less, not measured | About 140 KB for both runs (measured) | Almost none |
| A row can list every call | No | Up to the cap | After a request |
| New shapes for a run | A second description of a run | One wrapper around existing models | None |
| The timeline (#4084) can reuse the parts | Yes | Yes | n/a |
| What peers do | Airflow's list embeds a small run object | None found | Home Assistant's list has only the time; the trace is fetched |

**Recommendation:** A was recommended on size; the user chose B, and kept it after the measured size grew with the second run. One wrapper, `AppRun`, serves both `newest_run` and `last_action`. They sit on `AppActivity`, since they're what the app did and share the rule that `None` means the query failed. All three new parts are also `None` when an older server doesn't send them. Their docstrings say so, and the CLI's warning about missing parts (`warn_missing_activity` in `src/hassette/cli/output.py`) skips a part whose key wasn't sent (`model_fields_set`), so it doesn't report a failed query. Each part is an `AppRunResult`, as `last_error` is a `LastErrorResult`: its `run` is `None` when the app has no such run, and the part itself is `None` when the query failed. When both are the same run it's sent twice, which keeps each part readable alone. The calls are oldest first and capped at 100, with the run's total number of calls, so a capped row can still say how many there were. The largest run in a week made 30. A run whose call records were deleted or dropped looks like one that made no call, so its list is empty and `last_action` can miss it. Both parts document this. The docstrings say that both parts ignore the grid's window and leave out a run that's still going. The one on `last_action` adds that it includes a failed run that made no call, calls that were refused or never sent, and calls that only fetched data.
**Pick A instead if** the response gets slow on a much larger install. **Pick C instead if** response size turns out to matter more than speed.
**Reversibility:** moderate (additive now; renaming a field later is a wire break)
**Ratified:** Chose the whole run and its calls, up to a cap and with the total, over a summary or an id, so a row can show what the run did from one request in shapes that already exist, accepting that an open Apps page fetches about 140 KB each time it refreshes itself, about every 4 seconds downstream, until #5232 picks a refresh rate for the rebuilt page.

### D5: What does the grid say about refused calls and failures?

**Situation:** the page's top section says what went wrong in words: "`water_if_dry` asked for `valve.open_valve` on the greenhouse valve. Device is offline." If only one instance of an app has the problem, the row names it. Today the grid sends the last error's message, type and time, without the handler (#2897), and nothing about refused calls.

**Deciding factor:** the problem row can be written from the grid alone.

**Options:**
- **A:** For refused calls in the window: the count, the latest one as an `ApiWrite` with the handler or job that made it, and the names of the instances affected. For errors: add the handler or job, and the names of the instances with failures. The handler or job is a `HandlerRef` (D7), as in D4.
- **B:** Counts only, and the page links to the app.
- **C:** Every refused call in the window.

| | A | B | C |
|---|---|---|---|
| Can name the handler, target and reason | Yes, for the latest | No | Yes, for all |
| Can name the affected instance | Yes | No | Yes |
| Most for one app in a day, downstream | One call and a count | A count | 96 calls |
| Covers #2897 | Yes | No | Yes |
| What peers do | None count refused calls. n8n shows failed runs per workflow as a count | Closest to n8n | None |

**Recommendation:** A, because it writes the approved row at a fixed size. The count follows the grid's window, and covers all time when there's no `since`, as `blocking_event_count` does. A refused call made outside any run (in `on_initialize`) counts, with no handler named. So does one whose run has no record, because it's still going or the record was lost. The call's `execution_id` is set only in that second case, so a client can tell them apart. Handler and instance names are the ones recorded with the run, so they may since have been removed or renamed; the field descriptions say so.
**Pick B instead if** the top section only needs to say which apps to open. **Pick C instead if** the page should list each refused call without opening the app. **Add a "since removed" mark to a named handler instead of documenting it if** the page needs to say so.
**Reversibility:** moderate (additive now; renaming a field later is a wire break)
**Ratified:** Chose a count, the latest refused call and the affected instances, plus the error's handler or job, over bare counts or every refused call, so the page can write its problem rows from the grid at a fixed size, accepting that earlier refused calls need the app's page, and that a call whose recorded answer was lost counts as refused after a restart. Chose to document that a named handler or instance may no longer exist over sending a mark for it, since links still work, accepting that the page can't say "since removed".

### D6: What about an app whose last run is older than the kept history?

**Situation:** runs are deleted after 30 days by default. A yearly or seasonal app then has no run to show, the same as one that never ran. Four of 59 apps downstream had none.

**Deciding factor:** don't add stored state for a rare row.

**Options:**
- **A:** Accept it. The app has no last run, and the page says no runs are recorded.
- **B:** Store each app's last useful run on its `app_manifests` row.

| | A | B |
|---|---|---|
| Seasonal app after 30 days | "No runs recorded" | Its last run |
| Cost | None | A migration, a write after every run |
| Changing D3 later | Applies to all history | Old rows keep the old answer |
| What peers do | Airflow, Dagster job rows and Prefect | Home Assistant and n8n |

**Recommendation:** A, because B adds a write to every run to help a few rows. The database retention project is next on the roadmap and is a better place to decide what outlives the history.
**Pick B instead if** knowing a seasonal app's last run matters to you now.
**Reversibility:** easy (B can be added later)
**Ratified:** Chose to accept that an app has no last run once its history is deleted over storing it separately, to keep one rule applied on read, accepting that a seasonal app looks like one that never ran until the database retention project revisits what outlives the history.

### D7: Which model names a handler or job?

**Situation:** each run, the latest refused call and the last error all say which handler or job was responsible. A released model, `BlockingHandlerRef`, already does that for blocking findings, with `kind`, `id`, `name`, `handler_method` and `instance_name`. Its name says "blocking", and its `kind` reads "listener" where every `Execution` reads "handler".

**Deciding factor:** a client reads one shape and one word for a handler.

**Options:**
- **A:** Rename it to `HandlerRef`, change its `kind` to "handler" or "job" (`OpenExecutionKind`), and use it everywhere. `HandlerKind` and its lenient alias are deleted.
- **B:** Rename it but keep "listener".
- **C:** Use `BlockingHandlerRef` as it is.
- **D:** Add a new model with matching field names.

| | A | B | C | D |
|---|---|---|---|---|
| Models for a handler or job | One | One | One | Two |
| `kind` agrees with the run beside it | Yes | No | No | Yes |
| Name fits a refused call or an error | Yes | Yes | No | Yes |
| Breaks imports of the old name | Yes | Yes | No | No |
| Breaks scripts reading "listener" in blocking findings | Yes | No | No | No |
| What peers do | unknown | unknown | unknown | unknown |

**Recommendation:** A, once the user chose to rename. It costs one breaking change instead of two. The model carries a run's kind and id a second time. `instance_name` stays optional, since old blocking rows lack it, but it's always set on the grid. The blocking findings' links on the site convert "handler" to the "listener" their URLs use, as other links already do (`frontend/src/utils/app-routes.ts`).
**Pick D instead if** nothing released may change.
**Reversibility:** hard (a released name and value)
**Ratified:** Chose to rename the released model and its "listener" value over a second model or keeping either old word, so there's one shape and one word for a handler, accepting a small breaking change for code that imports the old name or checks blocking findings for "listener".

## Assumed

- An app's newest run is found with one indexed lookup per handler and job. Evidence: `idx_exec_listener_time` and `idx_exec_job_time` (`src/hassette/migrations_sql/009.sql`); 0.05 s for 296 registrations over about 1M runs.
- An app's newest acting run is found by stepping back to its newest call with a recorded run, then checking the calls made since that run started for one that started later. Evidence: `idx_aw_app_ts` (`src/hassette/migrations_sql/024.sql`); 0.01 s for 59 apps, and the second step adds under 1 ms.
- Failed runs are found quickly only through `idx_exec_status_time`, and SQLite has to be steered to use it. Evidence: over the same 30 days, under 1 ms steered, against 417 ms for the plain query, which picks `idx_exec_source_tier_time`. That was with 11 failed runs in the whole history. Many more would cost more, since every failure is read.
- Runs of handlers and jobs since removed still count, as in the grid's other parts. Evidence: `get_all_app_summaries` in `src/hassette/core/database/telemetry/summary_queries.py`. The exception is a `once=True` handler that ran in an earlier session: its runs are deleted at the next start, not after 30 days. Evidence: `_do_cleanup_once_listeners` in `src/hassette/core/database/session_manager.py`. The field descriptions and the CLI docs say so.
- Only app runs count, never the framework's own. Evidence: `APP_SOURCE_TIER` in `app_grid`. `bus.wait_for`'s own listener is stored under the app's tier, so the newest run leaves out its successful runs by their `handler_method` (`WAIT_FOR_HANDLER_METHOD` in `src/hassette/bus/bus.py`). It makes no calls, and fails only when the author's `where=` raises (`_record_predicate_failure` in `src/hassette/core/bus_service.py`). Both parts count that failure, so the last action needs no such check.
- Adding optional fields to a response doesn't break the released client. Evidence: the `hassette_wire` package docstring, and `nox -s client_compat`.
- The frontend's list of windowed parts mirrors the wire package's, with a parity test. Evidence: `frontend/src/utils/app-data.ts`, `tests/unit/test_frontend_windowed_parts_parity.py`. All three new parts are computed with or without `since`, so none joins it.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- `HandlerRef.kind` and the grid's runs say "handler" while URLs say "listener", so the frontend converts in one named function, `urlKindFor`: the two vocabularies were easy to confuse when the conversion was inline.
- A run counts as an app's last action only if the app's own handler or job ran it: an app that calls Home Assistant through another app's `Api` stores the call under that other app, whose row would otherwise show a run it never made. Such a run is missed for the app that did run it. A refused call made that way still counts for the app whose `Api` sent it, with no handler named. No call in about 102,000 downstream came from one.
- `get_per_app_last_errors` now reads failures through the status index and returns the wire's `LastErrorResult`. It read every run in the window before, about 317 ms for 7 days and 1,076 ms for 30 downstream, against under 1 ms. `AppLastError` and its mapper only copied fields across, so they're gone.
- The refused-call query scans `api_writes`, which is within the no-new-index stance: 63 ms for all 102,000 calls downstream, 12 ms for a day.
- App Detail's activity, the run totals and `health.last_activity_ts` still count `wait_for` listeners as runs: they did before this change, and leaving them out would change numbers on pages it doesn't touch.
