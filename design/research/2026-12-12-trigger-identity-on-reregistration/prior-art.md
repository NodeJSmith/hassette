---
topic: "How schedulers decide a re-registered job's trigger changed"
date: 2026-12-12
status: Draft
---

# Prior Art: How Schedulers Decide a Re-registered Job's Trigger Changed

## The Problem

When an app registers a job under a name that already exists, hassette's `if_exists="skip"` returns the existing job only if the new registration is identical, and raises `ValueError` listing the differing fields otherwise. The trigger part of that comparison is `trigger_id()`. `Once` builds its id from the raw `"HH:MM"` input and leaves out `if_past`, so `Once("7:5")` and `Once("07:05")` compare as different (PR #4768, CodeRabbit), and two registrations differing only in `if_past` compare as the same (KI-003). Four review rounds have landed on this id. The question: what do comparable schedulers build trigger identity from, and do they compare triggers at all?

## How We Do It Today

- `Job.diff_fields()` (`scheduler/classes.py`) is the only consumer of `trigger_id()`. It compares the id plus job, group, jitter, timeout, args, kwargs, error_handler, mode and predicate. The id is never persisted.
- `if_exists="replace"` removes and re-registers without comparing. `"error"` (default) raises on any existing name.
- Ids per trigger: `After`, `Every`, `EntityTime` and `Daily` are built from parsed values (`Daily("7:00")` and `Daily("07:00")` agree, because the id comes from `daily_cron_expression(hour, minute)`). `Cron` uses the raw expression string. `Once` uses the raw `"HH:MM"` string, or the ISO instant for a `ZonedDateTime` input, and omits `if_past`.
- D9 made `Once`'s id spec-based (not the resolved fire time) so a re-registered `Once("07:00")` compares as unchanged while the first is pending.

## Patterns Found

### Pattern 1: Identity is the id/name only; the conflict policy decides, with no trigger comparison
- **Used by:** APScheduler 3.x and 4.x, Quartz, Celery beat (merge by name), cron-plus (by name), Temporal create
- **How it works:** A duplicate is detected by key (PK, dict, name). A caller-chosen policy then applies: replace, do_nothing, or raise. 4.x names these `ConflictPolicy.replace/do_nothing/exception`. 3.x has `replace_existing`. Quartz has `replaceExisting` on storeJob/storeTrigger and a bulk `overWriteExistingData`/`ignoreDuplicates` pair. Whether the new trigger is "the same" is never asked. `do_nothing` keeps the old trigger even if the new one differs.
- **Strengths:** Trivial, predictable, no canonicalization bugs. Policy and state (next fire time) stay separate from trigger identity.
- **Weaknesses:** `do_nothing` silently ignores a changed trigger. `replace` on every restart resets or recomputes the next fire time. The Stack Overflow questions above show confusion around restarts. [no source found] for any maintainer statement that this is a deliberate won't-fix.
- **Example:** https://github.com/agronholm/apscheduler/blob/master/src/apscheduler/datastores/memory.py (`add_schedule`)
- **Read:** apscheduler master `_enums.py`, `datastores/memory.py` L95-125, `datastores/sqlalchemy.py` L555-600, `_structures.py` L215-225; APScheduler 3.x `base.py` `_real_add_job`, `jobstores/sqlalchemy.py` `add_job`, `job.py` `__eq__`; Quartz `RAMJobStore.java` storeJob (read in full), storeTrigger (partly), `AbstractTrigger.java` L659; `XMLSchedulingDataProcessor.java` field names (grep only); cron-plus `cronplus.js` L1985-2005.

### Pattern 2: Always replace, by name, with no comparison (state carried over where it matters)
- **Used by:** Celery beat `merge_inplace`, node-red cron-plus dynamic add, APScheduler's `replace_existing=True`, pyscript (per file)
- **How it works:** On re-registration the old entry is overwritten wholesale. Celery copies task, schedule, args, kwargs and options onto the existing entry (keeping its last_run state). cron-plus deletes and recreates the task but keeps `count`. pyscript restarts every trigger in a file context when the source text, app_config or mtime differs.
- **Strengths:** No equality definition to get wrong. A same-name re-registration always matches what the user wrote last, including policy options (misfire, if-past).
- **Weaknesses:** The scheduler can't tell "unchanged" apart from "changed", so a rerun can reset next-fire/jitter state. It relies on carry-over fields staying correct.
- **Example:** https://github.com/celery/celery/blob/main/celery/beat.py (`merge_inplace`, `ScheduleEntry.update`)
- **Read:** celery `beat.py` L155-166 and L519-531; cron-plus `cronplus.js`; pyscript `__init__.py` L700-715, `global_ctx.py` `stop`.

### Pattern 3: Value equality on the parsed/expanded trigger (canonical), used for comparison but not for registration decisions
- **Used by:** Celery `crontab.__eq__` / `schedule.__eq__` / `solar.__eq__`
- **How it works:** crontab expands every field to a `set[int]` at construction (`_expand_cronspec`), so equality compares those sets plus `nowfun`. Raw strings play no part: `'*/5'` == `'0-59/5'`, and `hour='07'` == `hour=7` (verified by running it). Equality covers only what defines when the schedule fires. Options such as `relative` or timezone-ish `nowfun` are the only extras. Beat's reload path never calls it.
- **Strengths:** Gives the "7:5 == 07:05" behavior without any normalizer string.
- **Weaknesses:** It is an equality on the trigger only. Task args and options sit in the separate `ScheduleEntry`. Celery is also strict about syntax: `'0/5'` raises ValueError instead of being canonicalized.
- **Example:** https://github.com/celery/celery/blob/main/celery/schedules.py (`crontab.__eq__`)
- **Read:** celery `schedules.py` L124, L209, L725-735, L929; ran `crontab(...)==crontab(...)` locally.

### Pattern 4: No identity at all (fire-and-forget handles, caller cancels)
- **Used by:** AppDaemon (uuid handles), NetDaemon (IDisposable), rufus-scheduler (generated job ids), HA core `async_track_time_change` (unsub callback)
- **How it works:** Registration returns a handle. If the caller registers the same trigger twice, it fires twice. Dedupe is the app's job (cancel the handle first, or rely on the app being torn down and reloaded).
- **Strengths:** No decision to make, nothing to go stale.
- **Weaknesses:** Duplicates after an app restart if a handle is lost. That is the exact problem `name` + `if_exists` was introduced to solve.
- **Example:** https://github.com/AppDaemon/appdaemon/blob/dev/appdaemon/scheduler.py (`insert_schedule`)
- **Read:** appdaemon `scheduler.py` L155-215 and `adapi.py` `run_once` docstring; HA `helpers/event.py` L1741 (signature); NetDaemon docs page (secondary: exa highlights of the docs page); rufus `scheduler.rb` (grep).

### Pattern 5: Policy options live inside the replaced object, not in its identity
- **Used by:** Quartz (misfire instruction is a Trigger field), APScheduler (misfire_grace_time, coalesce are Job/Schedule fields)
- **How it works:** if-past/misfire is trigger state. On `replace` it is overwritten with everything else, and no identity or hash includes it.
- **Strengths:** Mirrors "id is name, options are payload". A same-name re-registration that changes only the policy is honored under `replace`.
- **Weaknesses:** Under `do_nothing` (our `skip`) a policy-only change is silently dropped, which is the case our bug describes. No peer special-cases it. [no source found] of any peer where a policy-only change under do_nothing is detected.
- **Example:** `AbstractTrigger.java` (misfire fields)
- **Read:** Quartz `AbstractTrigger.java` (equals; I did not open the misfire field code), APScheduler `_structures.py` Schedule (fields).

## Anti-Patterns

- **Hash/compare a raw user string as the identity** [no source found]. Every peer either ignores the trigger (id-only) or compares parsed values (Celery). None keys on raw input.
- **Silent `do_nothing`:** APScheduler 4.x documents it as "keep the existing schedule as-is and drop the new schedule", so a changed trigger is dropped without any signal (a warning on drop would be our own addition; [no source found] for peers doing that).

## Emerging Trends

None found beyond the move in APScheduler 3.x to 4.x from a boolean to an explicit enum of conflict policies, and Temporal's explicit read-modify-write update.

## Gaps

- **Home Assistant core automation reload:** tried to find how reload decides an automation "changed". The sparse checkout showed `automation/__init__.py` is now a thin shim, and `entity.py` and `config.py` hold only `raw_config`. I did not locate the diff logic, so no claim is made.
- **NetDaemon:** the source repo wasn't cloned (the first clone URL was wrong). Docs only.
- **Kubernetes CronJob:** not read. Kubernetes apply semantics are declarative three-way merge, not comparable here.
- **Temporal and Stack Overflow:** exa highlights only, not opened in full.
- **APScheduler/Celery issues** asking for "replace only if changed" or trigger canonicalization: searched via exa once, found none. Absence is not proof; `gh search issues` was not run.
- Quartz `CronExpression` canonicalization (does `0/5` == `*/5`) not checked.

## Relevance to Us

- **Hassette's `skip` is stricter than any peer's.** APScheduler's `do_nothing`, the closest analogue, keeps the old job without comparing anything. Hassette's `skip` compares the whole configuration and raises on any difference. That choice is what makes trigger identity matter here at all, and it already compares policy-style fields (`mode`, `jitter`, `timeout`).
- **Canonicalizing `Once` to the parsed time matches the one peer with canonical equality (Celery's `crontab.__eq__`) and hassette's own `Daily`.** It is not extra machinery: `Once` already parses the string in `parse_hh_mm`.
- **Adding `if_past` to the id goes further than any peer**, none of which put misfire/if-past policy in identity. But no peer compares configurations on `skip` either. Inside hassette's own model, `if_past` is a policy option of the same kind as `mode` and `jitter`, which `diff_fields` already compares. Leaving it out is the inconsistency, not including it.
- **`Cron` has the same raw-string issue** (`"0 7 * * *"` vs an equivalent spelling). Celery canonicalizes by expanding to sets; doing that for hassette's croniter-based `Cron` would be new machinery, and no review has hit it. Peers mostly don't bother.

## Recommendation

- Build `Once.trigger_id` from the parsed value: `once:HH:MM` zero-padded from the parsed hour and minute (as `Daily` does), or the ISO instant for a `ZonedDateTime` input. This matches Celery and `Daily`, and costs nothing.
- Include `if_past` in the `Once` id. No peer does, but no peer has a comparing `skip`; within hassette's `diff_fields` it is consistent with comparing `mode` and `jitter`. It closes KI-003 for one more token in a string.
- Leave `Cron` alone and accept the limitation: equivalent cron spellings compare as different under `skip` and raise a clear `ValueError`, which is a loud failure, not a silent one. This is what peers do (no canonicalization outside Celery).

## Sources

### Reference implementations

| # | Source | Type | Opened | Takeaway | Relevance |
|---|---|---|---|---|---|
| 1 | https://github.com/agronholm/apscheduler (master @ a37e6c9, 4.x dev): `src/apscheduler/_enums.py` (ConflictPolicy), `datastores/memory.py` add_schedule, `datastores/sqlalchemy.py` add_schedule, `_structures.py` Schedule.__eq__ | code | yes | Conflict is detected by id only (PK IntegrityError / dict lookup). do_nothing/replace/exception are applied with no trigger comparison. `Schedule.__eq__` is `self.id == other.id`. | Closest analogue of `if_exists="skip"`. do_nothing == our skip. |
| 2 | APScheduler 3.x `src/apscheduler/schedulers/base.py` `_real_add_job` (branch 3.x), `jobstores/sqlalchemy.py` add_job, `job.py` Job.__eq__ | code | yes | `store.add_job` raises ConflictingIdError on duplicate id; with `replace_existing` it calls `update_job` (full overwrite), otherwise raises. `Job.__eq__` compares ids only. No trigger `__eq__` exists in triggers/cron, date, interval (grep found none). | Same: id-only. |
| 3 | https://github.com/celery/celery `celery/schedules.py` (`crontab.__eq__`, `_expand_cronspec`, `schedule.__eq__`, `solar.__eq__`) | code | yes | crontab equality compares the parsed, expanded `set`s for minute/hour/dom/moy/dow plus `nowfun`. Not raw strings. I ran it: `crontab('*/5')==crontab('0-59/5')`, `minute='5',hour='07'` == `minute=5,hour=7` are all True. | Only peer found with canonical, parsed-value equality. |
| 4 | celery `celery/beat.py` `ScheduleEntry.update`, `Scheduler.merge_inplace`, `PersistentScheduler.setup_schedule/_create_schedule` | code | yes | Config reload never calls `__eq__`. `merge_inplace` unconditionally copies task/schedule/args/kwargs/options onto the existing entry by name. Stored state is wiped only on a tz or utc_enabled change. | "Always replace by name" design. |
| 5 | https://github.com/quartz-scheduler/quartz `simpl/RAMJobStore.java` storeJob/storeTrigger, `impl/triggers/AbstractTrigger.java` equals, `xml/XMLSchedulingDataProcessor.java` | code | yes (storeJob and equals read in full, storeTrigger partly) | `replaceExisting` boolean on storeJob/storeTrigger. Trigger `equals` is `getKey().equals(other.getKey())`. The misfire instruction is a field on the trigger and travels with the replacement. The XML loader has a bulk policy `overWriteExistingData` (default true) / `ignoreDuplicates` (default false). | Policy is on the call, not a diff. Misfire policy lives inside the replaced object. |
| 6 | https://github.com/AppDaemon/appdaemon `appdaemon/scheduler.py` insert_schedule, `adapi.py` run_once/run_daily docs | code | yes | Every call makes a fresh `uuid4().hex` handle under `schedule[app_name]`. No name, no dedupe, no comparison. A time in the past always rolls to the next day (documented in `run_once`; there is no if_past knob). | Peer for Once("HH:MM"). Does not handle the problem. |
| 7 | https://github.com/custom-components/pyscript `custom_components/pyscript/__init__.py` ~L700-715 (reload diff), `global_ctx.py` stop() | code | yes | `@time_trigger` is declarative in source. A reload compares whole-file source text, app_config and mtime. Any difference stops every trigger in that file context and re-creates them. Triggers have no id and are never compared individually. | Raw-text compare at file granularity (coarsest). |
| 8 | https://github.com/Steve-Mcl/node-red-contrib-cron-plus `cronplus.js` ~L1985-2005 (dynamic add/update) and createTask | code | yes | A dynamic add is keyed by `name`. If a task with that name exists, it is `deleteTask`ed and `createTask`ed again, carrying over `count` (and the isDynamic flag). Input is validated first. The existing and new expression are not compared. | Always-replace by name, with state carry-over. |
| 9 | https://github.com/home-assistant/core `homeassistant/helpers/event.py` async_track_time_change (sparse checkout) | code | yes (signature/docstring only) | Time tracking returns an unsubscribe callback. No id and no re-registration semantics. The helper is not the place this would be decided. | Does not handle the problem. |
| 10 | https://netdaemon.xyz/docs/user/extensions/extensions_scheduling/ | docs (found via exa highlights; the source repo isn't cloned) | partial | IScheduler (Rx) `Schedule/ScheduleCron` returns an IDisposable. There are no ids and no dedupe. The scheduler wrapper cancels everything when the app stops. Cron is parsed by Cronos. | Does not handle the problem. App reload tears down everything. |
| 11 | https://github.com/jmettraux/rufus-scheduler `lib/rufus/scheduler.rb`, README (grep for overwrite/duplicate: nothing) | code | yes (grep only) | Jobs get generated ids. There is no overwrite or dedupe option. The caller does `unschedule` and then schedules again. | Does not handle the problem. |
| 12 | https://typescript.temporal.io/api/classes/client.ScheduleAlreadyRunning and https://github.com/temporalio/sdk-typescript/blob/main/packages/client/src/schedule-client.ts | docs and SDK source (exa highlights only) | partial | `create` throws ScheduleAlreadyRunning when the id exists (strict "exception" policy). `update(updateFn)` fetches the current schedule, applies a function and sends the whole definition. The server doesn't diff specs. | Explicit read-modify-write instead of dedupe. |
| 13 | Stack Overflow, e.g. https://stackoverflow.com/questions/53849423 and /54671555 | Q&A (highlights) | no | The standard APScheduler answer to "jobs duplicate on restart" is `id=... , replace_existing=True`. | Shows the user-facing idiom is always-replace. |
