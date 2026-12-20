# Design: How a test hands an `App` its `Api` double

**Date:** 2026-12-19
**Status:** ratified
**Mode:** sketch
**Issues:** #4882
**Parent:** design/specs/177-resource-construction-model/design.md
**Prior art:** design/research/2026-12-19-per-app-collaborator-test-seams/prior-art.md, design/research/2026-12-18-resource-construction-peers/research.md, design/research/2026-12-04-test-api-double/research.md

## Summary

This picks up item 4 of the parent ledger (#4882), which implements the parent's D4. Items 1–3 have landed: building a `Bus` or `Scheduler` writes nothing to shared services (#4875), no service is read through the root during construction (#4880), and `Hassette` is built in one step with `AppTestHarness` running on a real root (#4881).

`App.__init__` (`src/hassette/app/app.py`) builds `Api`, `Scheduler`, `Bus`, `StateManager` and `Integration` with `self.add_child(cls)`, plus an `AsyncStore`. Its only seam is `api_factory: type[Resource] | None`, a parameter with no underscore that no docs page mentions and whose only caller is `AppTestHarness`. This ledger treats it as internal (Posture). `AppTestHarness._setup` (`src/hassette/testing/app_harness.py`) passes `api_factory=RecordingApi` and then attaches the app to the harness root by hand (`harness.hassette.children.append(app)`, `app.parent = harness.hassette`).

Parent D4 ratified a generalized seam: `App` accepts substitute *classes* for all five children. That was ratified before the per-app prior-art pass. That pass and a look at the real consumers challenge it on three counts:
- No peer has a public per-child class parameter on the app's constructor.
- `AppTestHarness` substitutes only `Api`.
- The other planned consumer, #1331's lifecycle-free `make_app`, was designed around *instances*: autospec mocks of the app-facing surface, as hautomate's `bare_app` assigns today. Whether it still needs them is unconfirmed (see D1).

This ledger re-decides the seam (D1), how many children it covers (D2), and whether the harness keeps attaching the app to its root (D3). D1 and D2 supersede parent D4 where they differ from it. Following the pickup convention, the parent ledger isn't edited: this ledger is where later pickups and the milestone's close-out find the override. The parent's Done-when clause for this item ("`App` accepts substitute classes for its user-facing children") is met in its amended form, an `Api`-only private seam.

Homes, as the recommendations stand:
- The seam is a private keyword-only class argument on `App.__init__`, built through `add_child` (D1, D2).
- `AppTestHarness` passes it, and it builds the app the way `AppFactory` does, with no parent and not a child of the root (D3).
- `api_factory` is removed. It was always internal, so it gets no migration note and no docs change.

Out of scope:
- The `Api` double's own shape (`RecordingApi` → `FakeApi(Api)`, #1347 and siblings).
- #1331's other needs (`store`, `task_bucket`, and doubles for the other four children), which #1331 re-sketches against whatever this lands.
- The root's `_build_*` factory methods.

## Posture

- **Failure handling:** loud. No fallbacks; a wrong substitute fails at construction or first use.
- **Compatibility:** clean break (pre-v1). `api_factory` is treated as internal, as it always was: it is removed with no alias. The PR gets no `!` title, no `BREAKING CHANGE:` footer, no upgrade note and no docs change.
- **Scope:** minimal. The seam covers what a real consumer substitutes today. #1331's instance-shaped needs stay with #1331.
- **Rollout:** ship outright, no flag.
- **Hardening:** project defaults.
- **Altitude:** `build`. One session builds it.

## Decisions

### D1: Where does the `Api` substitution seam live, and what does it take?

**Situation:** Today `App.__init__` takes `api_factory=<class>` and calls `self.add_child(api_factory or Api)`. If the result is a real `Api`, it then calls `record_writes_for(app_key, instance_name)`. `AppTestHarness` is the only caller in the repo, and no docs page mentions the parameter. The root has its own seam for services: protected `Hassette._build_<service>()` methods, which `HarnessHassette` overrides with doubles that do no outside I/O. Their stated contract is "one per service a test harness replaces". #1331's `make_app` will also need to put doubles into an app. Its paused design used instances (autospec mocks that aren't started), not classes. A fourth shape was ruled out: protected builder methods on `App` that the harness overrides. That would mean building a dynamic subclass of the user's app class, which changes `type(app)` under test.

**Deciding factor:** the smallest seam that serves the one real consumer (`AppTestHarness`) and keeps every child built through `add_child`, without settling #1331's open question. Whether `make_app` needs instance doubles is not established: #1331 chose autospec mocks back when building a real `Bus` or `Scheduler` had side effects and the root was half-built, and #4875 and #4881 have since fixed both. Today it could plausibly build real children on a cheap real root, with a fake `Api` class.

**Options:**
- **A:** A root builder. `Hassette` gets a protected `_build_app_api(app)` that returns `app.add_child(Api)`. `HarnessHassette` overrides it to add a `RecordingApi` when a switch is on. `AppTestHarness` turns the switch on through `HassetteHarness`'s constructor. `App.__init__` gets no seam parameter.
- **B:** A private factory argument on `App.__init__`, for example `_api_factory: Callable[[App], Api] | None`. When it is unset, the app runs `self.add_child(Api)` plus `record_writes_for`. When it is set, the factory decides: the harness passes one that adds a `RecordingApi` child, and a later `make_app` can return an instance that isn't a child.
- **C:** A private class argument on `App.__init__`, `_api_cls: type[Resource] | None`, always built through `add_child`. This is today's `api_factory`, renamed and made private. The app records its writes (`record_writes_for`) only when `_api_cls` is unset, so it is told it has a substitute instead of inferring it from `isinstance(self.api, Api)`. That inference would flip silently once a `FakeApi(Api)` (#1347) exists.
- **D:** Public class arguments, as parent D4 ratified (`api_cls=`, `bus_cls=`, …, or a public container).

| | A | B | C | D |
|---|---|---|---|---|
| Public surface added | A switch on `HassetteHarness` | None | None | Five args, or a type and an arg |
| Serves `AppTestHarness` | Yes | Yes | Yes | Yes |
| Can carry non-child instance doubles (a possible #1331 need, unconfirmed) | Yes (a stand-in root overrides it) | Yes | No (widening to a factory later is additive) | No |
| Every child built through `add_child`, identity from its parent | No (an override may return anything) | No (a factory may return a non-child) | Yes | Yes |
| Substitution mechanisms (root builders plus any app seam) | One (root builders) | Two (root builders, app argument) | Two | Two (one of them public) |
| Keeps root builders to I/O services | No (an app's `Api` isn't an I/O service) | Yes | Yes | Yes |
| Changes apps under `HassetteHarness` | Only when switched on | No | No | No |
| Size of the change | Medium | Small | Smallest | Small |
| What peers do | faust `_new_*` root factories | NetDaemon constructor injection, kept private like faust's | No peer | No peer has a public per-child class param |

**Recommendation:** C. It is the smallest change, it adds no public surface (every peer's seam is private or test-only), and every child stays in `children` with its identity set at construction. It leaves #1331 free to decide whether `make_app` needs instances at all. If it does, widening the private class argument to a factory is additive. A puts an app concern on root builders whose contract covers I/O services, and its switch has to travel through `HassetteHarness`'s public constructor. B builds now for an instance need nobody has confirmed. D is surface no peer carries.
**Pick B instead if** #1331's need for non-child instance doubles is settled now. **Pick A instead if** one substitution mechanism for every double matters more than keeping app concerns off the root. **Pick D instead if** users should build an `App` with their own children outside `hassette.testing`.
**Reversibility:** easy (private, so making it public later is additive)
**Pinned behavior:** with `_api_cls` set, `app.api` is an instance of that class, is in `app.children`, and nothing calls `record_writes_for`. With it unset, `app.api` is an `Api` that records the app's writes.
**Ratified:** Chose C (a private `_api_cls` class argument, built through `add_child`) over B, A and D, to serve `AppTestHarness` with the smallest seam that keeps every child in `children` with its identity set at construction, accepting that #1331 widens it to a factory itself if `make_app` turns out to need non-child instance doubles. The sketch challenge (Finding 1) added gating write recording on `_api_cls is None`, rather than keeping the `isinstance` check or leaving the decision to each double, so the seam itself says the app has a substitute. The accepted cost is that an explicit `_api_cls=Api` skips recording.

### D2: Does the seam cover only `Api`, or all five user-facing children?

**Situation:** Parent D4 and #4882's acceptance criteria call for substitutes for `Api`, `Scheduler`, `Bus`, `StateManager` and `Integration`. In the repo, `AppTestHarness` substitutes only `Api`, and its tests run the real `Bus`, `Scheduler`, `StateManager` and `Integration` against harness services. There are no doubles for those four in `hassette.testing`. #1331's `make_app` wants doubles for all of them, plus `store` and `task_bucket`, which this issue leaves out. The parent's Done-when for this item reads "`App` accepts substitute classes for its user-facing children".

**Deciding factor:** don't build seams without a caller.

**Options:**
- **A:** `Api` only. #1331 extends the seam with the fields it needs, in the shape its re-sketch chooses. This supersedes parent D4's "five", and #4882's body and criteria get updated to match.
- **B:** All five now, as parent D4 says. `AppTestHarness` uses only the `Api` one.

| | A | B |
|---|---|---|
| Seam fields with no caller | 0 | 4 |
| Matches the parent and the issue as written | No (supersedes D4) | Yes |
| Room for #1331 | It adds the fields it needs, as classes or widened to factories (D1) | The fields exist, but may have the wrong shape for #1331 |
| What peers do | Substitute only the edge a test uses (parent brief Q2) | No peer offers per-child seams for the whole app |

**Recommendation:** A, because four seams with no caller is surface added on a guess, and #1331, which would use them, may need a different shape (instances, plus `store` and `task_bucket`).
**Pick B instead if** #1331 is close enough that its shape is known now and matches this seam.
**Reversibility:** easy (private fields can be added later)
**Ratified:** Chose A (`Api` only) over B (all five), superseding parent D4's five-child seam, to add no seam without a caller, accepting that #4882's body and criteria need updating and #1331 adds its own fields.

### D3: Does `AppTestHarness` keep attaching the app to the harness root?

**Situation:** After building the app, `AppTestHarness._setup` runs `harness.hassette.children.append(app)` and sets `app.parent = harness.hassette`. Production doesn't do this: `AppFactory` builds every app with no parent, and nothing adds apps to the root's children. The lines date from the original harness (#492). Writing `parent` after construction is the shape the parent ledger avoids, because a resource's identity derives from its parent at construction. Tracing the code shows nothing depends on the attach:
- **The root never shuts the app down.** `Hassette`'s shutdown stops only children whose types were in its startup waves, which are computed once at construction (`src/hassette/core/core.py`, `_init_waves` and `_shutdown_children`). The harness appends the app after `harness.start()`. Teardown order already rests on `AppTestHarness`'s exit stack, which shuts the app down itself.
- **Identity doesn't depend on the attach.** The logger name, `unique_name` and log identity are computed in `Resource.__init__` (`src/hassette/resources/base.py`), where the app already had `parent=None`. The later write changed only `owner_id` and the walk in `has_app_ancestor`.
- **Failure routing is unchanged.** `has_app_ancestor` (`src/hassette/testing/app_harness.py`) stops at the `App` by `isinstance` before taking any parent step.
- **`depends_on` lookup is unaffected.** It filters the root's children by service type, and an app never matches.
- **The change isn't visible to users.** `AppTestHarness` keeps its root private (`_harness`), so it needs no migration line.

Existing tests already cover the failure paths: a failing `on_initialize` (`tests/integration/test_app_harness_startup_failures.py`), and a failing handler, a failure attached as a note when the test body raises, and a raising shutdown hook (`tests/integration/test_app_harness_failures.py`). As a cross-check, all 526 tests in the 39 files that use `AppTestHarness` passed with both lines removed. What D3 gains is no `parent` write after construction and no `owner_id` flip.

**Deciding factor:** the harness builds the app the way production does.

**Recommendation:** delete both lines. The harness then builds the app exactly as `AppFactory` does: no parent, and not one of the root's children.
**Pick "pass `parent=` at construction" instead if** something turns up that needs the harness's root to own the app, such as a teardown path that relies on the root shutting it down.
**Reversibility:** easy
**Pinned behavior:** an app built by `AppTestHarness` has `parent is None` and is not in the harness root's `children`.
**Ratified:** Chose deleting the manual attach over passing `parent=` at construction, so the harness builds the app as `AppFactory` does, accepting that the harness root no longer owns the app (it never shut the app down; the harness's exit stack does). The sketch challenge (Finding 4) had the traced reasoning and the existing failure-path tests recorded as D3's evidence, in place of the test probe, rather than adding duplicate tests or a migration line for a private attribute.

## Assumed

- Building an app's children has no side effects on shared services, so a test can build a real child with its real parent. Evidence: parent D5 (#4875, landed) and parent D3 (#4880, landed).
- `RecordingApi` subclasses `Resource`, not `Api`. Assigning it to `App.api` (typed `Api`) therefore needs a cast, which stays in `App.__init__` until a `FakeApi(Api)` (#1347) makes the seam typable as `type[Api]`. Today, write recording is gated on `isinstance(self.api, Api)`, and D1 replaces that gate. Evidence: `src/hassette/testing/recording_api.py` (`class RecordingApi(Resource)`), `src/hassette/app/app.py` (`cast("Api", ...)`, `isinstance(self.api, Api)`).
- `api_factory`'s only caller in the repo is `AppTestHarness`. Two tests pin it: `tests/unit/test_framework_injection_points.py` and `tests/integration/test_app_test_harness.py`. No docs page mentions it. Evidence: a grep of `src`, `tests`, `docs` and `examples`.
- Real user apps don't call `App.__init__` with `api_factory`. They go through `AppFactory` or `AppTestHarness`. Evidence: parent ledger Assumed (first bullet), and the hautomate corpus.
- `AppFactory` builds apps with no `parent`, and no production code adds an app to the root's `children`. Evidence: `src/hassette/core/app_factory.py` (the `app_class(...)` call), and a grep for `children.append` and `.parent =` under `src/`.

## Build

- [x] Implementation and tests committed
- [x] No `api_factory` reference left (`grep -rn api_factory src tests docs examples` returns nothing): the two pinning tests and their docstrings are renamed, and `AppTestHarness.api_recorder`'s error names the harness rather than any parameter (for example, "AppTestHarness builds the app with a RecordingApi; this app was not built by it")
- [ ] #4882's body and acceptance criteria are edited to match D2 and the Posture: `Api` only, no `!` title, no footer, no migration notes (shown to the user before posting)
- [x] Docs: no docs-site change (Posture); the `_api_cls` parameter gets a docstring line
- [ ] Ship-time challenge

**Calls made during the build:**
- `App.__init__`'s `parent` parameter is kept, though nothing passes it now: `AppFactory` never did, and the harness never passed it either (it set `parent` after construction). Removing a constructor parameter is outside this ledger's scope.
- The substitute is stored with a `cast("Api", ...)` only on the `_api_cls` branch; the default branch is typed `Api` with no cast, so the cast goes away with #1347.
