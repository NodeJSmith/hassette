---
topic: "Re-review of the Testing API Redesign milestone (#1336) before work starts"
date: 2026-12-04
status: Draft
---

# Testing API Redesign: milestone re-review

The milestone was planned in July 2026 without per-decision prior art. Since then about 118
commits have touched `src/hassette/testing/`. This review checks each open issue against main (with
probes), against hautomate's tests, and against four new prior-art briefs:

- `2026-12-04-harness-failure-surfacing/` (#1328, #1329, #1340)
- `2026-12-04-harness-lifecycle-arrangement/` (#1330, #1331, #1338, #1861)
- `2026-12-04-harness-drain-and-clock/` (#1339, #1342, #1346, #661)
- `2026-12-04-test-api-double/` (#1347–#1353, #1355, #2731)

## Bottom line

- **The Done-when still holds, and none of its core problems is fixed yet.** Startup failures still
  surface as a 5 s `TimeoutError`. Handler and job exceptions are still swallowed. Shutdown failures
  still exit cleanly. The harness still works after exit. On-the-ground evidence: hautomate keeps
  `bare_app` and `FakeStore` against private `hassette.store._helpers` (27 files), plus 63
  `AsyncMock` patches of `Api` methods.
- **Prior art makes most issues lighter than written.**
  - #1328 and #1340 reuse things that already exist (the startup joiner task and
    `ShutdownOutcome`).
  - #1346 drops its per-event operation IDs.
  - #1353 drops checkpoints.
  - #1352 becomes three small checks.
  - #1861 doesn't need building.
- **Three issues are wrong about where the bug is.**
  - #1329: the harness stub isn't what swallows the error. Handler tasks die in the Bus and
    Scheduler buckets, which the drain doesn't watch.
  - #1340: shutdown doesn't raise; the harness throws away the returned outcome.
  - #1861: it describes `AsyncMock` wiring that no longer exists.
- **27 open issues become 3 design clusters plus a few standalone items.** The decisions inside each
  cluster depend on each other, so each cluster gets one sketch, not one per issue.

## Proposed shape

### Cluster 1: failure fidelity (#1328, #1329, #1340), first

This is the smallest and highest-value cluster, because today these bugs produce false passes. The
decisions are few and independent, so they can be made inline without a sketch:

- `DrainError` becomes an `ExceptionGroup` subclass.
- Registered error handlers still run, and the original exception still fails the test.
- On teardown failure, a note is added to the body's exception.
- Whether `ShutdownOutcome` carries hook exceptions (the only production change in this cluster).
- Whether lingering tasks at exit fail the test.

The tmpdir criterion in #1340 is dropped, because cleanup can't raise.

### Cluster 2: harness lifecycle, clock and drain: one sketch

Covers #1330, #1338, #1342, #1346 and #1339, plus #1517 and the new restored-entity seed gap.

- **Lifecycle:** a single-use state machine with four states, CREATED → ARRANGING → RUNNING →
  CLOSED (#1338 proposed six).
- **Arranging:** `autostart=False`, then arrange, then `await h.start()`. Time control works while
  arranging (#1330).
- **Clock:** one clock per harness, held in a ContextVar that `date_utils.now()` reads, with a start
  time passed to the constructor. This removes the global lock (#1342).
- **Drain:** a pending timer counts as settled. Work is scoped by ownership. Lingering tasks are
  checked at exit against a snapshot taken after startup. Rename to `drain()` (#1346).
- **Advancing time:** `advance_time` becomes async and steps through each due time (#1339 folds
  in). Open decision: a 60 s repeating job fires 60 times over a simulated hour, not once.

### Cluster 3: the API double: one sketch, prototype first

Covers #1347, #1348, #1349, #1350, #1351, #1352, #1353, and the leftovers from #1355.

- **Pivot:** `FakeApi(Api)` as a subclass. The production `ApiSyncFacade` becomes its sync surface,
  which deletes about 1,400 lines of codegen. Prototype first, to confirm it constructs without
  `Api.__init__`'s transport.
- **Cost:** an async test body can no longer call `harness.api.sync.x()` directly. hautomate has
  zero such calls.
- **Records:** frozen `ApiCall(method, kwargs)` snapshots. One store, with deep copies in and out.
- **Outcomes:** `set_outcome(method, *outcomes)` for configured results.
- **Reset:** `clear_calls()` alongside `reset()`.
- **Parity:** three checks (#1352).
- **Rename** (#1347) goes last: the class becomes `FakeApi` and `harness.api_recorder` becomes
  `harness.api` (119 uses in 21 hautomate files).
- **#2731** follows this cluster or gets folded into it. Drop the `blocked_by #2731` link on #1348.

### After the clusters

- **#1331 `make_app`:** a small sync builder with autospec'd dependencies, `**overrides`, and an
  in-memory store double that uses the real codec and supports `type=`. Rewrite the issue from
  "cache" to "store". It can go with cluster 2 or after it.
- **#1357:** a real race (73,898 of 80,000 cross-contaminated in the probe), small and independent.
  Fits between PRs.
- **#1359 remainder:** run the wheel smoke test on 3.12–3.14, and add a `make_app` step after #1331.
- **#1335 docs:** stays last.

## Issue dispositions

| Issue | Disposition |
|---|---|
| #1328, #1329, #1340 | Keep, and rewrite bodies (stale `test_utils/` paths, wrong mechanism in #1329/#1340) |
| #1330, #1338, #1342, #1346 | Keep and rescope per cluster 2 |
| #1339 | Fold into #1346/#1342 (`advance_time` steps), or keep as its own step under the cluster 2 ledger |
| #1344 | Keep. Small and independent. Decide: missing seed + omitted `old_value` → raise (rec.) or creation |
| #1345 | Keep, including the atomic `set_states` criterion (a half-applied batch is a real failure regardless of current callers). #1517 joins the milestone as its own bug |
| #1347–#1353 | Keep and rescope per cluster 3 |
| #1355 | Close as done (#3130, #3132). Contract suite → #1352. `get_attribute` aliasing bug → #1349/#1350 |
| #1331 | Rescope: store double, `make_app` shape |
| #1861 | Close when #1330 and #1351 land. The garage_proximity case becomes a configured `get_history` |
| #1862 | Close. `Scheduler.list_jobs()` is public; hautomate's one private `get_all_jobs()` call is inside a `HassetteHarness` test that only exists because of #1861 |
| #1356 | Move out of the milestone. `make_mock_hassette` is internal-only now |
| #1357 | Keep. Body says "cache" |
| #1359 | Keep the remainder only (most shipped in #3135) |
| #1358 | Moved out of the milestone, kept open. #1234 was closed not-planned, so the blocker is dropped. Reuse the `client_compat` pattern after the API settles |
| #1335 | Keep, last |

**Add:** #1517 (second `set_state` ignored, still reproduces), a new issue for seeding persisted
declared-entity values before start, and the `get_attribute` alias bug (or a criterion on #1349).

**Verify and close outside the milestone:** #2581 (likely fixed by #4590).

**Leave out:** #936, #661 (answer the investigation and park it), #4159, #4038, #2715.

**Undecided:** whether public `create_hass_event` is needed (hautomate imports it from
`_factories`), or whether `simulate_event` plus public factories already cover that.

## Housekeeping

- **Tracker #1336:** fix the stale `test_utils/` paths, the "cache" references and the #1234 policy
  reference. Tick #1337, #1343 and #1354. Note #934/#1286/#814 as not-planned.
- **Roadmap:** the Module Boundaries row says #2731 comes after the redesign; that matches, once
  #1348's `blocked_by` link is dropped.
- **Done-when:** add "the hautomate test suite needs no private `hassette.*` imports".

## Decisions (2026-12-04)

- Issue bodies get fact fixes plus a link to the relevant brief. They don't adopt the briefs'
  recommended designs: the cluster sketches decide those.
- #1345 keeps its atomic `set_states` criterion. #1331 drops "one bounded state shape", so
  `make_app` stays small and state seeding stays with the harness.
- #1358 moves out of the milestone and stays open.
- The Done-when gains the hautomate private-import check.
- #1339 stays its own issue. #1861, #1862 and #1355 close now. #1356 moves out.
