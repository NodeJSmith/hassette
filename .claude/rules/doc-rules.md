---
paths:
  - "docs/**"
---

# Documentation Rules

How to write Hassette documentation. `design-completeness.md` governs WHEN docs are needed; this file governs HOW to write them.

## Scope

`design-completeness.md` lists the triggers for when documentation is required. That list is the minimum. Also document: exception types a user might catch, configuration options they might set, and behavioral patterns that would surprise them if undocumented. When a trigger fires, follow the rules below. A trigger decides that the change gets documented; "What to Leave Out" decides how much detail the page carries.

## Every Section Answers a Reader Question

Every section answers a question a reader of that page brings. A section that answers none is cut, not kept for completeness.

## What to Leave Out

Pages grow one true, harmless sentence at a time: each PR or review round adds a caveat, and nobody removes one. Before adding a detail, name the reader who would act differently for knowing it. If that reader is rare, the detail goes in the docstring, a code comment, or nowhere.

- **Edge cases of edge cases.** Document the limit a reader will hit, not every type, timing or input that reaches it. "Only `SecretStr` and pydantic's other secret types are hidden" is enough without the list of containers that are hidden whole.
- **Internals presented as behavior.** Row sizes, flush intervals and queue mechanics stay out unless the reader sets or observes them.
- **What another page already explains.** One page owns each explanation. Elsewhere, give it a sentence at most and link.

A review finding that something is undocumented isn't a reason to document it. It has to pass the same test. Real risks still get their warning (see [Design-Level Caveats](#design-level-caveats-get-a-warning-admonition-never-just-a-non-goals-line)), in a sentence or two.

## No History

Docs describe the current release, never how it got there. Don't say what Hassette used to do, what a setting or method was called before, which release changed it, or why an earlier design was dropped. Delete that text when you find it, and state the current behavior if the page doesn't already.

- **Not this:** "Earlier versions masked fields whose name matched `token`. That heuristic is removed. Type a field `SecretStr` to mask it."
- **This:** "Only `SecretStr` fields are masked."

History has two homes: the release notes and the upgrade page. No other page gets a "Migrating from earlier versions" section or an "Upgrading from 0.N" note. Two things aren't history: comparing Hassette with AppDaemon in the migration guide, and what a reader on the current release still sees because of old data or files, stated as present behavior.

## The Upgrade Page

The release notes list every breaking change. `docs/pages/operating/upgrading.md` holds only the ones whose fix doesn't fit there: several steps, a decision to make first, or a before and after to compare. A change that fits in a release-note bullet doesn't get a section, and a section doesn't repeat behavior another page describes.

- **Group by release**, newest first, under `## Upgrading to 0.N`. The heading says who it applies to, so sections don't.
- **Prune old releases.** Keep the five newest minor releases, counting ones that have no section here. For anything older, the release notes only need to name the change, because the full steps stay on the page at an older tag. "Reading the Changelog" links to that tag. If its page lacks the steps you're removing, add a link to the last tag that has them.
- **Keep what still breaks a setup.** A pruned change moves to "Upgrading From 0.N or Earlier" only if it still stops Hassette from starting, stops apps from loading, or silently falls back to a default. Raise 0.N to the release just before the oldest one kept, and say in the section which release made the change.
- **Keep linked anchors.** Published release notes link to sections by anchor. Keep the anchor for as long as the section exists.

## Audience: User Docs vs Contributor Material

The test for a page is the reader's job: would an app author need this to build, run, or debug an app? If not, it explains hassette's internal machinery for people working on hassette itself and does not belong among the user docs. Detail that users need to look up goes in docstrings and the generated API reference instead.

Contributor material has three homes:

- **`docs/pages/internals/index.md`**: one published overview of how the system fits together (event pipeline, service startup order, required vs optional services, service states, how apps attach). It sits in the nav after Troubleshooting, outside the user sections, opens with a contributor banner, and stays under about 2,000 words of prose. Add to it only what explains the system's shape. A mechanism's details go in the next home.
- **Path-scoped rules under `.claude/rules/`**: subsystem invariants and mechanisms, loaded automatically when someone edits that code.
- **`design/`** for design records (see `design/README.md`) and **`CONTRIBUTING.md`** for process.

A user page may link to Internals as background for a mechanism, but it still states on the page itself whatever behavior an app author or operator relies on.

## Voice

> **Voice direction lives in `voice-guide.md`.** The rules below remain for reference but voice-guide.md takes precedence for tone and sentence-level style.

Hassette docs should feel like a patient friend who's already built the thing you're building and wants to save you the mistakes they made. Friendly. Encouraging. Concrete. The reader should feel like they're getting good advice, not reading a manual.

### The voice in practice

**Write this:**
> Sensors like temperature or humidity often emit bursts of near-identical readings. This recipe waits until a value has been stable for a set period before reacting.

**Not this:**
> The event bus provides a debounce mechanism that can be applied to state change subscriptions. This functionality is particularly useful for sensors that emit high-frequency updates.

**Write this:**
> `debounce=10.0` means the handler won't fire until the sensor has been quiet for 10 seconds. Any new event during that window resets the timer, so rapid fluctuations are silently discarded.

**Not this:**
> The debounce parameter specifies the duration in seconds for which the system will await a period of inactivity before invoking the registered handler callback.

### Voice rules

1. **Use "you" and "your" in getting-started and recipe procedure sections.** In concept and API reference pages, make the system the subject instead — see voice-guide.md rule #10.
2. **Lead with what it does, not what it is.** Every first mention of a Hassette term (`App`, `Bus`, `Scheduler`, `Api`, `StateManager`, `AppConfig`) must define it by function, not by category. "The scheduler runs functions at specific times" not "The scheduler is a service that manages timed execution." "`AppConfig` loads and validates settings from `hassette.toml`" not "`AppConfig` is a Pydantic settings model." The category is invisible to the reader; the function is what they need.
3. **Use concrete examples in prose, not just code blocks.** "like temperature sensors that report every 2 seconds" not "such as high-frequency update sources."
4. **Short sentences for concepts, longer ones for flow.** Introduce an idea in one punchy line. Then explain how it works in a sentence or two that builds on the first.
5. **Active voice.** "Hassette connects to Home Assistant" not "a connection is established." Passive voice makes prose feel distant and academic.
6. **Name the benefit, not just the feature.** "so you don't accidentally react to sensor noise" not "which provides event filtering capabilities."
7. **Don't hedge.** "This works with any entity type" not "This should generally work with most entity types." If there are exceptions, name them instead of hedging.
8. **Don't over-explain things the reader already knows.** If someone is reading the scheduler docs, they know what "running a function after a delay" means. Don't define scheduling from first principles.
9. **Celebrate simplicity when it's real.** When something genuinely is easy, say so: "That's it — three lines and your lights turn off when you leave." But only when the example actually is short. Don't manufacture a celebration for features that require genuine complexity.

### What this voice is NOT

- Not chatbot cheerful. No "Great news!" or "You're going to love this!" Let the content be the excitement.
- Not condescending. Don't explain Python basics. Don't say "simply" or "just" before hard things.
- Not sloppy. Friendly doesn't mean imprecise. Technical terms are fine when they're the right word — just introduce them before using them.

### Prose anti-patterns

AI-generated docs have specific tells. Watch for these:

- **Copula avoidance.** "Serves as", "acts as", "functions as" when you mean "is." The bus *is* a pub/sub system, it doesn't "serve as" one.
- **Significance inflation.** "Pivotal", "crucial", "fundamental", "robust." If everything is crucial, nothing is. Use plain words.
- **Dangling -ing phrases.** "Highlighting the importance of...", "Ensuring that handlers..." These add words without adding meaning. Delete them or expand into a real sentence.
- **Synonym cycling.** Don't call it a "handler", then a "callback", then a "listener function", then a "subscriber" in the same section. Pick one term and repeat it.
- **Filler hedging.** "It is important to note that" means nothing. "In order to" is just "to." "Due to the fact that" is just "because."
- **Abstract metaphor nouns.** "Leverage", "utilize", "facilitate", "surface" (as a verb). Use "use", "use", "help", "show."

## Page Structure

The voice and approachability rules above are hard requirements. The structures below are defaults — adapt them when the content demands a different shape. See "Pages that don't fit a template" below for named exceptions.

### Concept pages (core-concepts, advanced)

1. **Opening line** — what this thing does and why you'd use it. One or two sentences. No preamble.
2. **Basic example** — the simplest useful version. 3-10 lines of code that do something real. Show the result or effect.
3. **How it works** — walk through the example. Explain the key parts. This is where you introduce terminology.
4. **Common patterns** — 2-3 variations that cover typical use cases. Each gets a short example with a sentence of context.
5. **Depth** — for topics with significant advanced content, split depth into sibling pages rather than collapsing it on the main page. The bus page links to `handlers.md`, `filtering.md`, `dependency-injection.md`. The main page stays approachable; the sibling pages go deep. For smaller topics where a separate page isn't warranted, use collapsible sections (`??? note "Advanced: ..."`) inline.
6. **Next steps** — links to sibling depth pages, related concept pages, relevant recipes.

### Recipe pages

1. **Problem statement** — one paragraph describing the real-world situation. Use a concrete example ("Your motion sensor fires every time a cat walks by").
2. **The Code** — a full, runnable app with config. This is the main attraction.
3. **How it works** — walk through the code, explaining each decision. Call out the Hassette features being used and link to their concept pages.
4. **Verify it's working** — a concrete verification step: a CLI command (`hassette log --app <key>`) or web UI action (the app's page) the reader runs to confirm the automation fires. Show expected output.
5. **Variations** — alternative approaches or tweaks for different scenarios.
6. **See also** — links to concept pages for the features used, and related recipes.

### Getting-started pages

1. **What you'll build / What you'll learn** — a brief bulleted list of concepts covered. Tells the reader upfront whether this page is worth their time.
2. **Prerequisites** — what they need before starting. Keep this minimal.
3. **Steps** — numbered, each producing visible progress. Maximum 4-5 major steps. Sub-steps are fine but the top-level count should stay small.
4. **Next steps** — where to go from here. Link to the next tutorial or a relevant recipe.

### API reference pages

API reference is auto-generated by mkdocstrings from docstrings. When adding a new public module or class:

- Add it to the `PUBLIC_MODULES` allowlist in `tools/docs/gen_ref_pages.py`
- Write clear docstrings on the class and its public methods (one-liner summary, parameter descriptions via type hints, usage example if the method is non-obvious)
- Don't duplicate reference content in concept pages — link to it instead

Reference pages are for lookup. Concept pages are for learning. If you're explaining when or why to use something, that belongs on a concept page, not in a docstring.

### Pages that don't fit a template

Some pages follow their own structure. Named exceptions:

- **Index/overview pages** — introduce a section and link to its children. No "How it works" needed.
- **Troubleshooting pages** — problem/solution format. Each entry: symptom, cause, fix.
- **Migration guides** — comparison-driven (old way vs new way), using tabs for side-by-side.
- **CLI reference** — command/flag/example tables. Structured for scanning, not reading.

## Examples

Code examples are how users learn Hassette. They're more important than the prose around them.

### Progression within a page

Start minimal, grow to realistic. On a concept page about bus handlers:

1. **Minimal** — the core idea in 3-5 lines. Just the handler registration and callback, no surrounding app boilerplate. This is a teaching fragment, not a copy-paste-ready example.
2. **Realistic** — a complete app with config, showing the feature in context. Includes the imports, the config class, the lifecycle hook. This is what users copy.
3. **Advanced** (optional) — shows composition with other features (scheduling + bus, conditions + predicates). Only when the combination is non-obvious.

Don't show all three if the concept is simple enough that minimal and realistic are the same thing.

### Snippets and drift prevention

All code examples — including minimal fragments — live in tested snippet files. Snippets are external `.py` files in a `snippets/` subdirectory co-located with the page that includes them. A page at `docs/pages/core-concepts/bus/index.md` uses snippets from `docs/pages/core-concepts/bus/snippets/`. CI type-checks all snippets via Pyright, and imports each one and runs its `test_` functions (`uv run nox -s docs_snippets`). A snippet that imports an app from the reader's project uses `my_apps.<module>`; `tests/docs_snippets/plugin.py` maps each module to a file and lists the snippets that can't run.

**Full file include:**
```
--8<-- "pages/core-concepts/bus/snippets/subscribe_example.py"
```

**Fragment include via section markers** (for minimal examples):
```python
# In the snippet file:
# --8<-- [start:subscribe]
self.bus.on_state_change("light.kitchen", handler=self.on_light_change)
# --8<-- [end:subscribe]
```
```
--8<-- "pages/core-concepts/bus/snippets/bus_subscribe.py:subscribe"
```

This way minimal fragments are slices of tested files, not standalone untested code. When the API changes, Pyright catches the break in the full file, and the fragment stays in sync.

### Example rules
- **All code comes from snippet files.** No inline code blocks for examples. Use `--8<--` includes so every example is CI-tested. Minimal fragments use section markers; realistic examples include the full file.
- **Show the outcome.** After a code block, briefly say what happens when it runs. "When the sensor crosses 75°F, the handler fires and turns on the fan." The reader should be able to predict behavior before running it.
- **One concept per example.** An example that demonstrates debouncing should not also introduce conditions, predicates, and dependency injection. Layer concepts across examples, not within them.
- **Real entity names.** Use `light.kitchen`, `sensor.outdoor_temperature`, `binary_sensor.front_door` — not `entity.my_entity` or `sensor.test_sensor`. Real names help readers map to their own setup.
- **Keep lines under 80 characters.** The docs content area is narrow — long lines force horizontal scrolling, which makes code hard to read. Break function signatures across multiple lines, use short variable names, and extract intermediate values. If a line is too long for the rendered page, it's too long for the snippet.

## Layering for Skill Levels

One canonical page per concept. Beginners read the top; experienced users scroll down. Don't maintain separate beginner and advanced versions of the same page.

- **Start every page assuming the reader just finished the getting-started guide.** They know how to create an app, register a handler, and run Hassette. They may not know predicates, conditions, or dependency injection yet.
- **Introduce terms before using them.** First mention of a concept should be a brief definition with a link to its page: "a *predicate* (a function that decides whether to run the handler — [see Predicates](...))" — then use the term freely after that.
- **Use collapsible sections for depth.** `??? note "Under the hood"` or `??? note "Advanced: custom trigger types"` for content that would break the flow for beginners but is valuable for experienced users.
- **Don't gatekeep.** If a concept has a prerequisite, summarize it in one sentence and link to its page rather than telling readers to go read something else first. The reader's momentum matters more than perfect ordering.

## Admonitions

Use sparingly. An admonition should feel like a friend tapping you on the shoulder, not a textbook sidebar.

| Type | When to use | Tone |
|------|-------------|------|
| `!!! tip` | A shortcut, convenience, or "you might not know this" moment | Helpful, saves time |
| `!!! warning` | Something that will bite you if you miss it — security, data loss, silent failures | Direct, specific about the consequence |
| `!!! note` | Context that's important but would break the flow inline — syntax quirks | Informational, brief |
| `??? note "..."` | Collapsible deeper context — under the hood explanations, alternative approaches | Optional depth |

Don't stack admonitions. If two warnings appear back-to-back, merge them or reconsider whether the prose needs restructuring. More than one admonition per screen height is too many.

### Design-Level Caveats Get a Warning Admonition, Never Just a Non-Goals Line

A design doc's `## Non-Goals` and `## Edge Cases` sections are planning artifacts — reviewers and future implementers read them, but app authors never do. When a design-level finding identifies a real, user-facing risk or limitation (a race that isn't fully closed, a footgun in a specific calling pattern, a constraint that will surprise someone who follows the documented recipe exactly), noting it only in `design.md` is not documentation — it is a private acknowledgment that the risk exists. The corresponding docs page must carry a `!!! warning` admonition stating the same risk in the same place a reader would hit it (immediately after the code or recipe it applies to), not a passing clause folded into surrounding prose. Non-Goals and Edge Cases entries may cross-reference the docs page's admonition (see `design/specs/112-wait-for-bus/design.md`'s Edge Cases section for the pattern), but the admonition is the actual documentation; the design doc entry is not a substitute for it.

## Jargon and Prerequisites

Hassette uses concepts from async Python, dependency injection, and Home Assistant. Not every reader knows all three.

- **Python async**: Don't explain `async`/`await` syntax. Do explain Hassette-specific async patterns ("all handlers run in Hassette's event loop, so they won't block each other").
- **Dependency injection**: Don't assume the reader knows the term. Show the pattern first ("the handler receives the new state as a parameter — Hassette fills it in for you"), then name the concept ("this is called dependency injection").
- **Home Assistant concepts**: Don't explain what entities, services, or automations are. Do explain how Hassette maps to them ("a Hassette `App` is like an AppDaemon app or a Home Assistant automation, but written in Python").
- **Hassette-specific terms**: Always define on first use within a page. Bus, Scheduler, App, StateManager, Resource — these are Hassette vocabulary and need introduction.

## Mermaid Diagrams

All Mermaid diagrams in `docs/` use this palette:

| Role | Fill | Stroke | Use for |
|---|---|---|---|
| **User-facing** | `#e8f0ff` | `#6688cc` | App code, per-app resources, browser |
| **Data / services** | `#f0f8e8` | `#88aa66` | Data sources, caches, routing |
| **Framework internals** | `#fff0e8` | `#cc8844` | Shared services, transport, dispatch |
| **Per-app resources** | `#f8f0ff` | `#8866cc` | When distinguishing per-app from shared |
| **External / neutral** | `#f0f0f0` | `#999` | Home Assistant, terminal states |
| **Error states** | `#ffe8e8` | `#cc6666` | FAILED, CRASHED |

Use `flowchart TD` by default, subgraphs with background colors for grouping, and 1-2 lines of text per node; move details to prose or tables below the diagram.

## Verify with Persona and Accuracy Reviews

When a change adds or edits a docs-site page under `docs/pages/`, run two reviews on the touched pages before shipping: `doc-persona-review` (is the page *followable*?) and `doc-accuracy-review` (is the page *true*?). They are siblings — the persona walkthrough catches gaps a writer who knows the system can't see (terms used before they're defined, missing prerequisites), and the accuracy pass catches prose that drifted from the code (wrong defaults, stale signatures, behavior that no longer matches `src/`). Snippets are Pyright-checked in CI; prose claims are not, so they drift silently after every `src/` change.

- **Scope both runs to the pages you changed**, not the whole section. Pass the page slugs (e.g. `core-concepts/api/methods`) so the reviews target your edits, not unrelated pages.
- **Act on findings caused by content you touched.** Pre-existing findings on untouched content are out of scope for the current change — file a follow-up issue if they're worth fixing, but don't let them block the PR.
- **Persona: verify each finding against the page, then fix it or dismiss it with a stated reason.** The review only reports problems that would stop a reader or make them do something wrong, and a good page normally comes back clean. A finding is in scope when its cause is in content you touched, even if what it reports is missing rather than on a changed line.
- **Accuracy: a confirmed `WRONG` or `OUTDATED_API` finding on touched lines is a blocker.** Triage each finding against the cited code first — the reviewer can be wrong, and a bad "fix" makes a true sentence false — then fix the ones that hold before shipping.

This applies to docs-site prose pages. It does not apply to docstring-only changes (the reviews read rendered pages, not API reference generated from docstrings) or to `design/`, `.claude/`, and other non-site documentation.
