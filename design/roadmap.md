# Roadmap

The single place that says what's being worked on, what's next, and what order actually
matters. Update it when an initiative changes column — not per issue.

Last reviewed: 2026-12-28

## How the pieces fit

| Piece | Means |
|---|---|
| **Milestone** | An initiative. Its description holds the **Done when** line. Being in the milestone means the Done-when needs it |
| **`epic:*` label** | Topic only ("related to HACS"). Apply freely; it never adds scope |
| **`topic:*` / `epic:correctness` labels** | Buckets. Never in a milestone unless an initiative's Done-when needs them |
| **Tracker issue** | Optional — only where there's a brief or discussion to hang off it (#1427) |
| **This file** | Which milestone is Now / Next / Later, and the forced orderings |

An initiative gets its milestone when it enters Now, or earlier once its Done-when can be
written (a brief plus filed issues). Having a milestone doesn't mean the work has started.
Until it has one, its `epic:*` label is just the candidate pool.

## How to choose what to work on

1. **Interrupts jump the queue.** A bug hurting a real house (yours or a user's), or a CI flake
   blocking merges, goes first. Fix it, then return to Now.
2. **Otherwise, work the one Now initiative.** Only one. Finishing it is what earns the next one
   the slot.
3. **Between PRs, waiting on CI, or low energy:** pull one small issue from a bucket.
4. **New idea?** File it and leave it in Later. Don't promote it mid-initiative.

## Follow-up issues: the Done-when decides scope

Scope is whatever the Done-when needs, nothing more and nothing less. It isn't locked in when
the milestone is created or when work starts, so a requirement discovered late joins the
milestone the moment the Done-when turns out to depend on it. Work that spawns out of an
initiative (review findings, "while I was in here", edge cases) gets triaged with one question:
**does the milestone's Done-when fail without it?**

- **Yes** → put it in the milestone.
- **It's a bug in code this initiative just shipped** → fix it in the current or next PR; it
  doesn't need its own issue unless it's big.
- **No** → file it with no milestone. Give it the `epic:*` label if it's on-topic, or a bucket
  label. It does not extend the initiative.

The initiative is done when its Done-when is true. At close-out, move any issues still in the
milestone that turned out not to be needed out of it, then close the milestone.

## Now

**Web UI redesign** (milestone *Web UI Redesign*). Every page gets an approved mock-up before any is
built (#5251), so the shared pieces fit all of them. Then the build: Apps first, because it's smaller
and creates the shared pieces, then App Detail, then the sidebar and status bar, then the other four
pages. Direction: `design/context.md`, Target Direction.

*App Reload Without Restart* is all on `main` and is being tried in a downstream app before it's
released. If the trial finds a problem, fixing it comes first. Once the release is out, close that
milestone.

## Next

Ordered. Only the first row is committed to start next; the rest can swap.

| Initiative | Milestone / pool | Why here |
|---|---|---|
| **DB retention** | pool: `epic:db-retention` | Self-contained, no dependencies |

## Later

| Initiative | Milestone / pool | Blocked on / note |
|---|---|---|
| **HACS webhooks & templates** | pool: #594, #46 (`epic:hacs`) | Webhooks (#594), `@template` (#46), HACS default store. Unblocked: app-declared entities (#3993) shipped 2026-11-24 |
| **DB as source of truth** | *DB as Source of Truth* | Design: `design/specs/132-db-source-of-truth/design.md`. #2695 lands first; the tail (WS invalidations, snapshot mode) is frontend-heavy. Makes the seed scripts servable to the UI |
| **v1.0 release** | pool: `release:v1.0.0` | Tag after every remaining planned breaking change |
| **Leftover frontend issues** | pool: `area:ui`, tracker #1427 | Many were written for the look the redesign replaces. As each redesigned page ships, close the ones it settles. Rescope what's left into a milestone if it's worth promoting. Individual UI *bugs* can still come in as interrupts |
| **Feature ideas** | unlabeled `type:enhancement` | The icebox. Promote an idea by making it an initiative, not by starting it |

## Dependency chains

These are the only forced orderings. Anything not on a chain can go in any order.

```
all breaking changes ──> v1.0 tag
#2695 required DB ──> #2992 WebContext ──> #2994 status from DB
#2695, #2990 write path, #2938 service_status scope ──> #1446 projector ──> #2806 issues registry ──> #2994 status from DB ──> #2995 WS invalidations ──> #2996 snapshot mode
#2992, #1446, #2991 job timing, #2555 apps cleanup ──> #2993 apps from DB ──> #2996 snapshot mode
#1446 projector ──> #2890 mixed-instance scenario ──> #2996 snapshot mode
#2989 seed anchor ──> #2996 snapshot mode
#5251 design every page ──> #5232 Apps page
#4084 timeline, #5233 App Detail data, #5232 Apps page ──> #5234 App Detail ──> #5235 sidebar and status bar
#5251 design every page, #5232 Apps page ──> #5236 remaining pages
#5264 Logs data ──> #5265 Logs page
#3280 counter registry ──> #5267 counters by time range ──> #5269 Diagnostics page
#4084 timeline ──> #5268 Diagnostics data ──> #5269 Diagnostics page
#5267 counters by time range ──> #2994 status from DB
#5271 setting sources, #2638 rejected reload, #4524 restart-only settings ──> #5272 Config page
```

Remove a chain once every step on it has closed.

## Buckets (never "done", never a milestone)

| Bucket | Label | Use for |
|---|---|---|
| Correctness | `epic:correctness` | Runtime bugs; becomes a milestone when a sweep is promoted to Now |
| Code quality | `topic:code-quality`, `source:quality-scanner` | Small mechanical fixes |
| Architecture | `topic:architecture` | Structural work; promote to an initiative if a cluster grows (e.g. the lifecycle coordinator split, #1721) |
| Docs | `type:documentation` | Followability and accuracy fixes |
| Test/CI infra | `area:testing`, `type:CICD` | Flakes (e.g. #2364) become interrupts when they block merges |
