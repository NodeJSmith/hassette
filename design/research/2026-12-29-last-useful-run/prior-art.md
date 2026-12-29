---
topic: "Showing each automation's last run in a list"
date: 2026-12-29
status: Draft
---

# Prior Art: Showing Each Automation's Last Run in a List

## The Problem

The redesigned Apps page gives every app one row that says what it last did. Showing the newest run is easy and often useless: it can be an idle timer tick, or a run caused by a restart. The question is which run to show, how to describe it over the API, and whether to work it out on read or store it.

## How We Do It Today

`GET /api/telemetry/app-grid` joins every app with run totals, a sparkline, its last error and its blocking events. It has no last run. `executions` records each run's trigger and outcome, and `api_writes` records each call a run made and how it ended. Both are kept for 30 days by default. There's no "did nothing" status: a run that asked for nothing is a success with no `api_writes` rows.

Measured on a downstream instance with 59 apps, about 1M executions and 104k writes:

- Finding the newest run of all 296 registrations took 0.05 s, with one indexed seek each. Finding each app's newest write took 0.01 s.
- 24 apps had a run in the last week that made a call, 30 had some other triggered run, 1 only ran on a timer, and 4 had no runs.

## Patterns Found

### 1. "Last run" means "last time it got to act" (filtered at write time)
- **Used by:** Home Assistant
- **How it works:** One timestamp on the entity, set when a run starts past conditions and mode limits. Condition-failed, over-limit and not-triggered evaluations only leave traces. Errored runs count, because the stamp is set before actions. No window and no fallback: an automation that never passed shows "Never". Persisted across restarts via restore-state (`entity.py` L426-432).
- **Strengths:** A noisy condition-failing automation never pushes out the last real run. Costs nothing to read.
- **Weaknesses:** The name misleads. It was reported in 2021 and again in 2026 and kept both times. It says nothing about outcome.
- **Example:** https://github.com/home-assistant/core/pull/56420
- **Read:** HA `entity.py` L532-556, `script.py` L2270-2348, FE `ha-automation-picker.ts` L384 and `data-table-columns.ts` L133-175.

### 2. Plain latest run, computed on read, any state
- **Used by:** Airflow, Dagster (jobs), Prefect
- **How it works:** Newest run by a timestamp or id. Failed runs count. Airflow run states are only queued, running, success and failed, with no skipped run state (`utils/state.py`); manual and backfill runs are not excluded from the card's latest run. Prefect excludes runs that never started. Usually paired with a short strip of recent runs.
- **Strengths:** Unambiguous. The page's time controls don't affect it: Airflow's `ui/dags` takes no date parameter for these runs, and Prefect hardcodes its own query.
- **Weaknesses:** One run hides recent failures (airflow#50621). Definitions drift between views (airflow#74482).
- **Example:** https://github.com/apache/airflow/issues/74482
- **Read:** AF `routes/ui/dags.py` L160-345 and L450-490; AF `ui/src/pages/DagsList/DagCard.tsx`; DG `SingleJobQuery.tsx`, `VirtualizedJobRow.tsx`; PF `cells.tsx` L55-95 and L197-245.

### 3. Evaluations that did nothing are a separate record from runs
- **Used by:** Dagster (ticks vs runs), Home Assistant (`script_execution`, trace buckets)
- **How it works:** "Did nothing" is a recorded status, not inferred. Dagster ticks have `SKIPPED` with a `skip_reason`, create no run, and the row shows latest tick and latest run side by side. HA records `failed_conditions`, `failed_single`, `not_triggered` and so on, and retains each bucket separately so no-ops can't evict real runs.
- **Strengths:** The user sees both "it is alive and checking" and "here is what it last did". No heuristic needed.
- **Weaknesses:** Needs a status written at run time. Neither covers "ran fine but happened to call nothing".
- **Example:** https://github.com/home-assistant/core/pull/179608
- **Read:** DG `VirtualizedScheduleRow.tsx` L320-345, `LatestTickHoverButton.tsx`, `instance/config.py` L287-306, `scheduler/instigation.py` (`TickData`); HA `trace/models.py` L20-60, `trace/util.py` L97-145.

### 4. Stored last-event per item, per outcome
- **Used by:** n8n (workflow statistics), Dagster (asset latest materialization), Home Assistant (`last_triggered`)
- **How it works:** Updated at write time. n8n upserts a count and `latestEvent` per (workflow, production|manual, success|error); one function decides what counts.
- **Strengths:** O(1) read. Survives history pruning, which n8n's PR states as a benefit. Success and failure don't overwrite each other.
- **Weaknesses:** Needs a backfill and a write on every run; the counting rule is frozen into stored data. A "within 7 days" preference can't be a single stored field: it needs both "last useful" and "last any" stored and chosen at read.
- **Example:** https://github.com/n8n-io/n8n/pull/42256 (shown in the executions sidebar, not the workflow list; `WorkflowCard.vue` shows updated/created only).
- **Read:** N8 `counting-rules.ts`, `workflow-statistics.ts`, `workflow-statistics.repository.ts` (upsert); DG `sql_event_log.py` L250-290; HA `script.py` L2348.

### 5. Performance trouble is fixed with indexes and per-item seeks
- **Used by:** Airflow
- **How it works:** `GROUP BY max(...)` or window ranking over all history is replaced by a correlated `ORDER BY ... DESC LIMIT 1` per item, plus a composite `(item_id, order_column)` index. #75873 reports 5.7 s to 8 ms on 5M runs; #79285 (open) 103 ms to 2.1 ms. No denormalisation in any of these.
- **Strengths:** Supports the planned indexed seek per registration.
- **Weaknesses:** The planner can pick the wrong index, and only for items whose runs are old (#74481, #75873). That is the dormant-app case, so it is worth testing with a skewed dataset.
- **Example:** https://github.com/apache/airflow/pull/74481
- **Read:** AF `routes/ui/dags.py` (`get_latest_run_info` comment); PR bodies listed above.

### 6. Failures shown as their own signal, not folded into "last run"
- **Used by:** n8n, Airflow, Home Assistant, Prefect
- **How it works:** n8n Insights gives failed count and failure rate per workflow inside a selected range. Airflow's dashboard has a current "failed Dags" count by latest run. HA raises a Repairs issue for an unknown service, records the error in the trace, and logs it. Prefect shows activity bars. AppDaemon shows only fired vs executed counters.
- **Strengths:** A newer good run doesn't erase the failure count.
- **Weaknesses:** These count failed runs. I found none that counts refused or unanswered outbound calls per item.
- **Example:** https://github.com/home-assistant/core/pull/76949
- **Read:** N8 `insights-by-period.repository.ts`; AF `routes/ui/dashboard.py` (signatures); HA `entity.py` (`ServiceNotFound` handler); PF `cells.tsx`; AD `events.py`, `state.py`.

## Anti-Patterns

- A field whose name promises more than it records (HA `last_triggered`; #56420, #181462). Say in the UI that the row shows the last run that did something.
- One "latest run" concept with several orderings or filters (airflow#74482).
- Letting a newer no-op hide an older failure (relay#191).
- A last-run value that silently misses one dispatch path, showing "never" (AppDaemon#1009).

## Gaps

- I found no project that prefers an older meaningful run over a newer no-op within a time window. The 7-day rule is `[no source found]`.
- I found no project that demotes startup/restart-caused runs `[no source found]`. HA's "Start" trigger goes through the same path as any trigger (read in `entity.py`; no separate branch seen).
- I found no project that groups short-interval timer items apart in a list `[no source found]`. The nearest is Jaah's folding of repeated rows in a per-item run history (docs only).
- Not handled at all: Node-RED (forum answers say nothing is built in; a grep of editor and runtime source for last-run fields found nothing), pyscript and NetDaemon (grep of source for last-run fields found nothing; neither clone showed an app list with run history). These are grep negatives, not proof.
- AppDaemon's current prebuilt admin UI (`assets/aui`) is minified and I did not analyse it. The negative rests on the Python callback attributes.

## Relevance to Us

- **No peer prefers a run that acted over a newer one that didn't.** Home Assistant comes closest: `last_triggered` moves only when a run gets past its conditions, so evaluations that did nothing don't count. Hassette can't copy that directly, because a handler that decides to do nothing still ran.
- **Peers keep the latest run independent of the selected time range**, and keep figures for the range separate. The planned design does the same.
- **Failures count everywhere.** A rule that lets an older call hide a newer failure would go against all of them.
- **Computing on read is normal**, with one indexed seek per item. That's what the measurement above does. Walking back through runs to find one that acted would not be, so the lookup has to start from `api_writes`.
- **No peer counts refused calls per item.** Hassette records them and the approved page shows them, so there's nothing to copy.
- **Startup and timer handling has no precedent.** That argues for the smallest rule that works.

## Recommendation

Compute on read, starting from the newest write and the newest failure, then falling back to the newest triggered run. Treat a failure as something worth showing, the same as a call. Say in the API's field description, and on the page, that this isn't always the newest run, since Home Assistant users have repeatedly misread `last_triggered`. Accept that an app whose last run is older than retention shows nothing, and document it.

## Sources

| URL | Type | Opened | Key takeaway | Relevance |
|---|---|---|---|---|
| HA `/homeassistant/components/automation/entity.py` | code | yes | A failed condition returns before the script runs, so `last_triggered` is not updated. Not-triggered evaluations are trace-only | Q1, Q3 |
| HA `/homeassistant/helpers/script.py` (~L2270-2348) | code | yes | `last_triggered = utcnow()` is set at run start, after the `failed_single`/`failed_max_runs` returns, before actions | Q1 |
| HA `/homeassistant/components/trace/models.py`, `trace/util.py` | code | yes | Traces are retained in separate buckets by outcome (finished, aborted, not_run, error, other, not_triggered) | noisy runs |
| https://github.com/home-assistant/core/pull/179608 (merged 2026-12-10) | PR | body (first part) | Why: frequent condition-failed triggers evicted the runs people care about | noisy runs |
| https://github.com/home-assistant/core/pull/56420 (closed 2021-09-21) | PR and comments | yes | Proposal to update `last_triggered` on every trigger was rejected. Maintainer: current behaviour is intended. Another: it "really means last_executed" | Q1 |
| https://github.com/home-assistant/core/issues/181462 (closed not planned, 2026-12-12) | issue | yes | Same complaint again, "by design" | pitfall |
| https://github.com/home-assistant/core/issues/56403 | issue | yes (body) | Original user report behind #56420 | pitfall |
| https://community.home-assistant.io/t/time-when-automation-was-triggered/834436 , https://community.home-assistant.io/t/how-to-know-if-an-automation-fired/739560 , https://community.home-assistant.io/t/automation-success-rate/504322 | forum | yes (search text) | Users misread the field; one asks for "last completion" and a completion rate in the list | pitfall |
| FE `/src/panels/config/automation/ha-automation-picker.ts`, `/src/panels/config/common/data-table-columns.ts` | code | yes | List column is the `last_triggered` attribute, "Never" when empty; no time range | Q1, Q2 |
| https://github.com/home-assistant/core/pull/76949 (merged 2022) | PR | body | Unknown-service call raises a Repairs issue, detected only when the automation runs | Q5 |
| AF `/api_fastapi/core_api/routes/ui/dags.py`, `/api_fastapi/common/db/dags.py` | code | yes | Recent runs and latest run computed on read (window function, `max(id)` group-by, correlated `LIMIT 1`) | Q1, Q2, Q4 |
| https://github.com/apache/airflow/issues/74482 | issue | yes | "Latest run" was defined three different ways across views | pitfall |
| https://github.com/apache/airflow/pull/74481 (merged), /75873 (merged), /67721 (merged), /79285 (open), /75803 (open), issue /79284 | PRs, issue | bodies | Latest-run performance fixed with indexes and per-item seeks, not denormalisation | Q4 |
| https://github.com/apache/airflow/issues/50621 (closed, completed) | issue | yes | Latest run alone hides recent failures; maintainer pointed to the recent-runs strip | Q1 |
| DG `/js_modules/ui-core/src/workspace/VirtualizedScheduleRow.tsx`, `SingleJobQuery.tsx`, `VirtualizedJobRow.tsx`, `automation/LatestTickHoverButton.tsx` | code | yes | Rows query `ticks(limit: 1)` and `runs(limit: 1)` separately; job rows `runs(limit: 5)` | Q1, Q3 |
| DG `/python_modules/dagster/dagster/_core/instance/config.py` (L287-306) | code | yes | Sensor SKIPPED ticks kept 7 days; other statuses have no expiry (-1). Schedule ticks all -1 | noisy runs |
| DG `/python_modules/dagster/dagster/_core/storage/event_log/sql_event_log.py` (L250-290), `schema.py` | code | yes | Latest materialization IS denormalised onto `asset_keys`, "way more performant" | Q4 |
| PF `/ui-v2/src/components/flows/cells.tsx` | code | yes | Last run = newest with non-null `start_time`, fetched per row; activity bars fixed at 1 week / 16 runs | Q1, Q2, Q4 |
| N8 `/@n8n/backend-services/src/executions/counting-rules.ts`, `/@n8n/db/src/entities/workflow-statistics.ts` | code | yes | Stored `latestEvent` per workflow per {production, manual} x {success, error}; blocked, canceled, chat excluded | Q1, Q3, Q4 |
| https://github.com/n8n-io/n8n/pull/42256 (merged 2026-12-01) | PR | body (first part) | Shows stored last production success and last production failure separately; pruning keeps those rows | Q1, Q4 |
| N8 `/modules/insights/backend/src/insights-by-period.repository.ts` | code | grep of the by-workflow query | Range-bound `failed` and `failureRate` per workflow | Q5 |
| AD `/events.py`, `/state.py`, `/threads.py` | code | yes | Per-callback `fired` and `executed` counters; I found no last-run timestamp or outcome in callback attributes | Q1, Q3 |
| https://github.com/AppDaemon/appdaemon/issues/1009 | issue | yes | Admin UI showed "never executed" for callbacks that ran (delayed `duration` path) | pitfall |
| https://discourse.nodered.org/t/how-to-monitor-each-node-red-workflow-execution-time/30455 , https://discourse.nodered.org/t/nodered-status-executing-flows/81890 | forum | yes | Nothing built in; build it in your flow | deliberately unhandled |
| https://docs.jaah.ai/using-jaah/automations/read-repeated-runs-folded-into-one-row | docs | yes | Consecutive skips folded into one row with a count; "Did work" filter | no-op noise |
| https://github.com/mileschintw/relay/pull/191 | PR (tiny project) | yes | Reversed a rule so skipped/cancelled runs no longer hide an older failure | pitfall |
| https://getmelta.app/blog/green-run-skipped-publish/ | blog | start of post | Skipped work shown as success went unnoticed for six days | pitfall |
| https://www.home-assistant.io/docs/automation/testing/ | docs | partly | "Run actions" and manual trigger behave as runs | manual runs |
