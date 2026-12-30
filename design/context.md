---
schema_version: 1
updated_at: 2026-12-30
---

# Hassette Design Context

This document defines the durable visual and interaction direction for Hassette's web UI, and the concrete rules that apply that direction to specific UI patterns (typography, spacing, tables, color, motion, and so on). It is the single design reference for the frontend — there is no separate implementation-rules file. It is not a pixel specification or an exhaustive catalog of every CSS value; where a rule cites a token or class, that's because the token is the stable thing to reference, not because every value is pinned here. The generated screenshots and the running frontend show the current baseline; this document explains what should remain recognizable as the interface improves, and gives concrete rules so agents don't have to invent conventions ad hoc.

Every rule below uses specific tokens, components, or values found in `frontend/src/global.css` and `frontend/src/components/` — check those files, not this document, when a rule and the running code disagree. Target Direction is the exception: most of it isn't built yet, so it disagrees with the code on purpose.

## Users & Purpose

Hassette's primary user is a developer or homelab operator checking Home Assistant automations. They may be debugging at a desktop or checking system health from a phone. They usually arrive with a concrete question:

- Is the system connected and are my apps running?
- Which app, handler, or scheduled job failed?
- Did an automation run, skip, time out, or stop firing?
- What error, log line, source location, or configuration explains the result?

The interface is an operational and diagnostic tool. It should make a quick health check easy without hiding the evidence needed for deeper investigation.

## Target Direction

This is the approved direction for the redesign, covering all five pages: Apps, App Detail, Logs, Config and Diagnostics. **All five pages and the shared shell (sidebar, top bar, Jump to) are built**, with the shared pieces in `frontend/src/components/new-look/` and `frontend/src/components/layout/`, and the look's tokens (`--look-*`) in `frontend/src/styles/new-look.css`. Structure and look are approved for every page, in light and dark. The sections after this one describe the pages that haven't been rebuilt.

- **Redesigning a page:** follow this section. Where it conflicts with a later section, this one wins.
- **Fixing or extending a page that hasn't been redesigned:** follow the later sections. Don't mix the two looks on one page.
- **When a redesigned page ships:** move what it settled into the later sections. Keep an old rule until no page uses it.
- **The shared shell** follows this section, and the global page, surface, text, line and font tokens in `global.css` take the look's values, so pages not yet rebuilt share its colors and font.

`design/research/2026-12-28-ui-direction/mockup.html` is the reference for those pages. Its two token blocks hold the approved light and dark colors, and its CSS holds sizes and spacing. The README beside it records what was rejected and why, the open questions, and the data the backend doesn't serve yet. Every page and tab has an approved mock-up, and they've been reviewed side by side. Get a mock-up approved before building a new page.

**The look**

The current UI reads as flat and muted. The new one uses color and depth on the things people read, not on the frame around them.

- One sans family throughout, Schibsted Grotesk. No serif titles. Geist Mono is for names from code: handlers, services, functions, error types, event fields and file locations.
- Content sits on raised panels over a tinted page. Panels hold rows. Don't put a panel inside a panel. A picture that has to be decoded doesn't belong.
- The headline sits on a tint for the worst thing it reports: red for a failure or an app that isn't working, amber for a refused call, green when there's neither.
- Every handler, job and app row has a colored icon for what starts it: something happening, a button press or a start by hand, a clock time or delay, or a repeating interval. A row with a problem gets a warning icon instead, and an app with no runs gets a neutral one. Use `lucide-react` icons.
- Hassette works the icon out from the registration, so app authors set nothing. The entity domains `event`, `button` and `input_button` count as a button press. With more than one kind of trigger, the first one listed wins. An app's row takes the icon of the run it describes.
- Inside a sentence, each style means one thing. Bold is a device. Code font on a pale blue tint is a name from code. Values, times, and True or False are plain text. The change that triggered a run ("**Stair motion off → on**") is bold as a whole.
- Leave out the tint where nearly everything is a name from code, such as a run's list of calls or the details under a handler. The big headline uses the page's own font throughout.
- Show a device by its friendly name. Its entity id stands in only when it has none.
- Green marks what worked: finished runs and accepted calls. Blue marks what's selected and the main button.
- Red is for failures and amber for refused calls, in every place that mentions them.
- Color isn't reserved for problems. Use it where it helps someone scan, and pair it with text or shape so it never carries meaning alone.
- Light is the default. Dark is navy, not grey, and follows the same rules. Text meets 4.5:1 in both, including on selected rows.
- Tabs are a row of words with the active one underlined in blue.
- Spacing sits between roomy and compact. The headline stays clearly the largest thing on the page.

**Every page**

People come here because something happened that shouldn't have, or something didn't happen that should have. Each page answers that before it reports general health.

- The page opens with a short headline that answers "what's wrong here?", and one smaller line of detail. Failures come before refused calls. With neither, it says nothing failed in the time range.
- Failed and timed-out runs are failures. A call that got no answer or was never sent counts with refused calls. Cancelled and skipped runs, and calls still waiting, are neutral.
- One time range covers the whole page, headline included, except on Apps: there it covers the headline and the apps that need a look, while each app's run shows whatever the range, with its date. The calls a search lists follow the range too, and their heading says which it is. The control sits in a bar above every page, in the same place, and no page adds its own. Config and an app's Config and Code tabs leave it out, since nothing on them depends on it.
- Say a run "called" something or "made no calls", never that it "did nothing": it may have done something Hassette doesn't record, such as its own web request.
- Times are 12-hour everywhere, including inside a schedule's text. Letting someone choose is #5255.
- A list is filtered with a row of dropdowns and a search beside them, not a row of buttons. A dropdown names what it filters and what's picked, and each option shows its count, routine runs included. An option that would show nothing is disabled and clearly fainter than the rest. The search box just says "Search" unless it covers more than the list under it.
- Anything cut short ("Show 2 more") opens in place. Don't write "and 2 more" with no way to see them.
- A dropdown's label says what it filters. Logs uses "Level", because "Show" hid what it was for there. Activity's "Show" picks what happened.
- A dropdown that sorts, or picks what each row shows, sits in the same row and always has one option picked. It turns blue when that isn't the default. On a phone the search goes on its own line under the dropdowns.
- A list sorted by time splits under day headings. The calls an Apps search lists don't: each row carries its day.
- What a list leaves out is counted in a "Not listed" line above it, and each count is a link that lists them.
- A row's problem comes before its time: "1 call refused", then "Ran today 10:05 AM".
- A search or filter that finds nothing says so in one panel where the list would be.
- Labels are plain nouns: Activity, Trigger, Filter, Logs. An event that a filter stopped "did not pass filter", and the reason reads "`is_dark` was False".
- The headline never claims more than Hassette recorded. A finished run and an accepted call don't prove the device moved.

**Apps**

- The headline counts the apps that need a look: a failure or refused call in the time range, or an app that failed to start or is blocked. Those apps come next, each with what went wrong in words.
- An app gets one row, however many instances it has. If only one instance has the problem, the row names it. A row also names any instance stopped while the others run.
- Every other app follows, so someone can work back from when something happened. Each row describes one run: what triggered it, then on its own line the handler, what it called and the device, as in "`darken_the_stairs` called `light.turn_off` on **Stair ceiling**". It names up to two devices and counts the rest. A run with no calls stays on one line: "Every 2 minutes. `ping_router` made no calls". The time and day are when that run started.
- Opening an app from its row lands on App Detail with that same run already open. Activity lists that run even when it would normally leave it out: a routine interval run, or one from before the time range.
- A "Run" dropdown picks which run. Rows are newest first by that run, split by day. "Last action", the default, is the app's latest run that made a call or failed. "Most recent" is its latest run of any kind. Nothing about a run's trigger or timing hides it.
- In the last-action view, apps that acted come first, then apps that ran but made no calls, each group newest first. In both views, apps with no runs recorded come after those, and stopped and disabled apps come last; the headline doesn't count them as running.
- A "Sort" dropdown picks the order: newest first, the default, or A to Z. A to Z is one list with no groups, under the panel of apps that need a look. It holds every app, stopped ones and the ones that need a look included, so an app is always in the same place. An app that needs a look says what went wrong there too, whichever run is picked.
- A row whose run failed shows it in red, even when the failure is outside the time range and the headline doesn't count it.
- Search matches app names and what the app did, and covers every app, including the ones listed as problems. It also lists recorded calls to any device whose name matches, for someone who knows what changed but not which app did it. Those rows take the icon of what triggered the run, or the warning icon if the call was refused.

**App Detail**

- The headline or its detail line names the handler that failed or was refused.
- An app is a collection of handlers and jobs. Each handler or job method gets one line: its name first, what triggers it in plain words underneath, and its own status on the right. A job also shows its next run.
- A trigger with many devices or filters is shortened: it names two devices, then counts the rest and the filters. When only some of the devices have filters, it says "some have filters" instead of a count. Picking the handler opens the full list of devices and filters, the file and line, and a link to the code. For a job it opens each scheduled job with its next run and a "Run now" button.
- Picking a handler also filters Activity to it, the same as choosing it in the Handler dropdown.
- An event filter names the field it checks ("`command` is tv_popup").
- "Activity" follows, newest first, filtered by handler, by what happened, and by search. Every run gets a row, with quick repeats grouped, except routine ones. A routine run is an interval job's run that succeeded with no call refused, whether or not it made calls. Those are counted in one line, and the count is a link that picks the handler. They get rows like any other run once someone picks a handler, picks something in Show, or searches. Near misses get rows too, and so does each Hassette restart, since it explains a gap. Restarts stay in the list when a handler is picked.
- A near miss is an event whose change matched but which a further condition stopped. It gets one line, "did not pass filter", so runs that did something stand out. Other mismatches aren't shown: they happen all day and there's nothing to do about them.
- A run's row shows its trigger and how many calls it made. The calls themselves are only in the opened run, so nothing repeats.
- With no run chosen on the way in, the newest failed or refused run starts open. With neither, none does.
- Opening a row shows its trigger, what it logged, and its calls to Home Assistant with each answer. A call leads with the action, then "on" and its devices one per line, or "No device". Refused calls come first. A near miss opens to its trigger and the filter that stopped it.
- The Code tab shows the app's file with line numbers, its name and a "Copy path" button. A "Go to a handler" dropdown lists the app's handlers and jobs with their lines, and picking one scrolls to where it's registered and marks that line. "View code" in an opened handler goes to the same place.
- An app with one instance says nothing about instances. With several, the status line says how many are running and what each other one is doing ("2 of 3 running. kitchen is stopped."), and the Instance dropdown marks each one that isn't running. "since" appears under All only when all are running and each start is on record, giving the last one's.
- Under All, the buttons say their scope ("Reload all 3", "Stop all 3"), and Start is offered for whichever aren't running and can be started, named ("Start kitchen", "Start 2 not running"). Stop asks first and names what it will stop. Reload starts every configured instance, so when one was stopped it asks first and says so. With one picked, the buttons, their accessible names and the question are about that instance.
- A failure on several instances lists each one that failed with its reason, then the ones that succeeded.
- Debug capture follows the same scope. When only some instances are capturing, the button turns it on for the rest and the page names the ones already on, so one press never turns another instance's capture off.
- The picked instance stays across tabs. A job that exists on several instances says which one each "Run now" runs.
- The Activity tab replaces the Overview and Handlers tabs. Logs, Code and Config stay, and Logs is the Logs page for that app: its headline, which counts only this app and names the handler the latest line came from, then the list with no App dropdown. The site-wide Handlers page goes too, since App Detail lists every handler and job.

**Logs**

- The headline counts the errors in the time range, or the warnings when there are no errors, and says where the latest came from. It's red for errors, amber for warnings, green for neither. A link filters the list to them.
- A line shows its time, the app and the whole message, wrapped, so nothing has to be opened just to be read. The app sits beside the message, and above it on a phone. Info is nearly every line, so only Error, Warning and Debug are named.
- The dropdowns are App, Handler, Level and Sort, always all there. Handler covers scheduled jobs too, as it does on App Detail. Once an app is picked, each line shows its handler in place of the app.
- Sort offers newest first (the default), oldest first, level with the worst first, and app, or handler once an app is picked. Sorted by time, the list splits by day. Sorted by level or app, it splits under those headings, newest first in each, and lines from an earlier day say so.
- Hassette's own warnings and errors are listed with everyone else's. Its info lines, and all debug lines, are counted in one "Not listed" line, and each count is a link that lists them.
- Opening a line shows its traceback, the function that wrote it, the file and line, and links to its run and to the logs around that time. The function's name comes with what it is: Handler, Scheduled job or Startup hook.
- While a line is open, new lines wait behind a "Show 2 new lines" link, so the list doesn't move under the reader.
- "Logs around this time", from a run or a line, opens Logs at that moment: every app's lines for five minutes either side, quiet ones included, with that run's own lines marked in blue. A link at each end adds five more minutes. No time range is selected then, one link goes to the latest logs, and another goes back to the run when that's where the reader came from. It always opens newest first with no filters.

**Config**

People come here to check what Hassette is running with, usually after changing something. The page is read-only.

- The headline says whether Hassette is using the latest edit. Red is for an edit it rejected: it names the file and the mistake, says Hassette kept the older settings, and says what won't work until it's fixed. Amber is for an edit Hassette hasn't read, since it doesn't watch the file by default in production, and for a change that needs a restart. Otherwise it's green, and says when the settings were last read and how many are overridden.
- Two lists follow, "Overrides" and "Defaults". Overrides comes first and is always open, because few settings are ever changed. Each row shows the value, with the default under it. A change that needs a restart shows the value in use, with the new one under it in amber.
- Defaults are in closed groups that share the names of Diagnostics' parts where they cover the same thing (`frontend/src/utils/hassette-parts.ts`). Each group says what it holds and how many settings. A setting's group, plain name and one-sentence description come from the config schema (`hassette/config/setting_ui.py`).
- A setting goes by a plain name. Opening it shows what it does, its name in the file and, for an override, where it was set. A default doesn't say that it's a default, since the list already does.
- One search covers every setting by plain name, official name, description and value, and opens each group with a match. While searching, one "All settings" list replaces the other two. When only the official name matches, the row shows it.
- A value reads the way a person would say it: "12 hours", "On", "Same as log level". A secret says "Set, hidden".
- An app's Config tab uses the same two lists, without groups or a headline. Its settings go by their names in code, since the app's author chose those, with the author's description under each. A setting the app requires has no default, and goes in Overrides. An override says where it was set only when that isn't the config file.
- When an app's instances have different values for a setting, its row lists each instance with its own. Otherwise the value appears once.

**Diagnostics**

This page is about Hassette itself: is it working, and was it working when something went wrong? An app that failed to start belongs to Apps, which leads with it, so it isn't repeated here.

- There are two tabs. Overview says what's wrong and what happened. Details holds the counts behind it.
- The headline says Hassette is working normally, or names the problem and what it means for apps. Red is for a part that isn't working now, amber for history that was lost. The detail line says how often it lost Home Assistant and restarted in the time range.
- The part with a problem comes next, already open. Then "Activity", then every other part.
- "Activity" lists restarts, lost connections, services that failed, and records that weren't saved, newest first and split by day. Each says how long it lasted. Opening one says what the reader would have missed, and links to the logs around that time.
- Services are grouped into parts by what they do: Home Assistant, Events and handlers, Scheduler, App loading, History, Logs, Integration, and Web UI and API. Each part has one line saying what it does. Opening it shows the services' code names, any error, and a link to its counters.
- A freeze is one slow piece of code holding everything else up. Say "froze", not "stalled" or "blocked". Freezes are listed in Details only, unless one lasts a second or longer, which also gets a row in Activity.
- Details lists what Hassette lost or failed to do, under the same parts, including counters at zero. A part with no counters is named at the end. Counters that lose the same thing for different reasons share a row, which opens to the reasons, the times and what it means for the reader. Amber marks a count above zero. A freeze only made things late, so it's never amber.
- Leave out anything Hassette skips on purpose or that fixes itself, such as a browser that fell behind and reconnected.
- Counters that belong to one handler or job, such as triggers skipped because it was still running, go on App Detail with that handler.
- When Hassette can't reach Home Assistant, the sidebar says so on every page. That's separate from the browser losing Hassette.
- Status comes from the running process and history from the database, so the page still says what's wrong when the database can't be read. "Working normally" waits for the database to answer.

**Jump to**

- "Jump to" sits at the end of the top bar on every page and opens with Ctrl+K or Cmd+K. On a phone it's a search icon at the far end of the header, after the connection status, with the menu button at the other end.
- It finds apps, handlers, scheduled jobs, the devices apps called, pages, and actions such as "Reload changed apps". Before anything is typed, it lists the pages and actions. Enter picks the first match and Esc closes it.
- A device gets one line however many calls it had, with the count: "Stair ceiling, 7 calls in the last 24 hours". The count follows the selected time range, or on Config the one last selected. Picking it opens Apps with that device in the search, which lists the calls. The calls themselves aren't listed in Jump to.
- A handler or job opens App Detail with that handler picked.

**Shared pieces**

Build each of these once. The first page to use one builds it so the others can take it as it is.

| Piece | Used on |
|---|---|
| Headline with its tint and detail line | Apps, App Detail, Logs, Config, Diagnostics |
| Raised panel, and the "nothing matches" panel | Every page |
| Row with an icon, two lines of text and a status | Apps, and App Detail's handlers and jobs |
| Icon for what starts something | Apps, App Detail |
| Dropdown for filtering, sorting or going to a handler | Apps, App Detail (Activity, Logs and Code), Logs |
| Search box | Apps, App Detail (Activity and Logs), Logs, Config |
| Row that opens in place | App Detail, Logs, Config, Diagnostics |
| Day headings | Apps, App Detail (Activity and Logs), Logs, Diagnostics |
| "Not listed" line | App Detail (Activity and Logs), Logs |
| Log list | Logs, and App Detail's Logs tab |
| "Logs around this time" link | App Detail, Logs, Diagnostics |
| Setting row | Config, and App Detail's Config tab |
| Text styles for devices, names from code and values | Every page |
| Tabs | App Detail, Diagnostics |
| Top bar: time range, link back, "Jump to" | Every page, with the time range left out where nothing depends on it |
| Sidebar, or the menu and search icon on a phone | Every page |

## Visual Baseline

This is the baseline for pages that haven't moved to the Target Direction.

The generated `docs/_static/web_ui_*.png` images are the source of truth for the established direction. `docs/screenshots.yml` defines the standard capture set. Representative anchors include:

- `docs/_static/web_ui_apps.png`
- `docs/_static/web_ui_logs.png`
- `docs/_static/web_ui_config.png`

Preserve their core structure and character while improving details incrementally. Do not redesign the product around a new concept unless that change is explicitly proposed and approved.

The baseline includes:

- Persistent desktop navigation with the connection status in the sidebar.
- A top bar with the time range and "Jump to".
- Serif page titles as an editorial accent within a technical interface.
- Dense tables.
- Light and dark themes with expressive operational colors.
- Direct access to logs, code, configuration, and execution history.

## Brand Personality

Hassette should feel calm, precise, trustworthy, and crafted. It is technical without pretending to be a terminal, and operational without resembling an enterprise control room.

The desired movement is **dense operational utility with editorial restraint**.

- **Dense**, because diagnosis depends on seeing related evidence together.
- **Operational**, because current state and recent outcomes matter more than decoration.
- **Editorial**, because hierarchy and typography should guide interpretation rather than merely contain data.
- **Restrained**, because exceptions need visual room to stand out.

The interface can use color confidently. Restraint means that color carries meaning, not that the product should become monochrome.

## Domain Language

The visual system should reflect Hassette's actual domain:

- Apps are registered runtime units with lifecycle and instance health.
- Handlers react to events; jobs run on schedules or triggers.
- Executions succeed, fail, skip, cancel, time out, or encounter backpressure.
- Health combines current state with recent behavior.
- Time windows change the evidence being inspected.
- Logs, source, configuration, and tracebacks explain outcomes.
- Disabled-autostart apps remain useful configuration evidence. Removed apps leave the lists; their history stays reachable from a direct link.
- Home Assistant is a connected external system, not the visual model for this UI.

Use this vocabulary in labels and explanations. Prefer `app`, `handler`, `job`, `execution`, `listener`, and `instance` over organizational or infrastructure metaphors.

## Signature Pattern

Hassette's signature interaction is the **evidence trail**:

1. A health summary identifies an exception.
2. The exception leads to the relevant app, handler, or job.
3. The detail view shows the latest outcome and execution history.
4. The user can reach the error, log line, source registration, or configuration that explains it.

This trail should be visible in page structure and links, not only available through search. Error summaries should lead somewhere useful. Detail views should keep context while revealing evidence progressively.

## Design Principles

### Lead With Health

Connection state and app health should be understandable at a glance. The sidebar keeps the connection status visible. Failed apps lead the Apps page and show in a banner on every other page.

### Make Exceptions Louder

Healthy states should be calm. Failures, degraded states, timeouts, and blocked apps should interrupt that calm with clear status color and plain-language context. Do not make every healthy item compete for attention.

### Keep Evidence Connected

Place the explanation near the status it explains or provide an obvious next step. Preserve context when moving from an app to a handler, execution, log entry, source location, or configuration value.

### Be Dense, Not Tiny

Keep useful information together, but do not achieve density through unreadably small type or compressed controls. Create hierarchy with grouping, alignment, type weight, spacing, and selective disclosure.

### Improve In Place

Prefer small, reviewable improvements to the established screens. Reuse existing navigation and interaction models unless changing them solves a demonstrated problem.

## Layout & Information Architecture

- Preserve the desktop sidebar, top bar and primary pages.
- Keep app detail as the center of diagnostic work. Activity, logs, code, and config are complementary evidence surfaces.
- Use tables for comparable records and scanning. Use cards or grouped sections when relationships and explanation matter more than column comparison.
- Avoid wrapping every section in a card. Borders, spacing, and surface changes should establish hierarchy before additional containers are introduced.
- Keep primary page content left-aligned. Reserve centered layouts for narrow empty or loading states.
- Maintain readable line lengths for prose and errors. Code, tables, and tracebacks may use the available width.

### Information Density

Hassette is a monitoring dashboard checked occasionally, not a trading terminal watched all day. Generous spacing is correct — it reduces cognitive load for infrequent use. But spacing should serve grouping, not fill the page.

**The test:** can you see the most important information on each page without scrolling? On the apps page: the headline plus the apps that need a look. On App Detail: the headline plus the handler lines. If you have to scroll past whitespace to reach content, the spacing is wasteful.

- Page padding: `--sp-7` on desktop. Don't reduce it.
- Section gaps: `--sp-7` between semantic groups on a page — see Spacing under Spacing, Shape & Depth below.
- Card internal padding: `--sp-5`.
- Table row height comes from cell padding (`--sp-2` vertical) plus line height — don't add extra. Rows should be compact enough to show 10+ without scrolling.
- Empty space at the bottom of a page is acceptable. Don't pad the bottom to push content up or center it vertically.

## Responsive Behavior

Responsive design should adapt the task rather than shrink the desktop screen.

- At desktop widths, keep navigation and the connection status persistently visible.
- Below the sidebar breakpoint, the sidebar becomes a header whose menu button opens the pages, with reliable focus management and dismissal.
- On mobile, prioritize connection state, current app health, recent failures, and the next useful action.
- Convert wide tables into priority-column or stacked-row presentations where horizontal scrolling would obscure meaning.
- In master-detail views, show the list and detail as separate steps on narrow screens, with a clear route back to the list.
- Do not remove critical actions or status information on mobile.
- Interactive targets should meet the `--sz-touch` minimum where touch input is expected.

### Breakpoints

Registered once in `frontend/src/global.css`'s `@theme inline` block and mirrored as `BREAKPOINT_*` constants in `frontend/src/hooks/use-media-query.ts` (`check-breakpoint-drift` catches drift between the two):

| Breakpoint | Value | Role |
|---|---|---|
| `tablet` | 1024px | Minor layout adjustments |
| `sidebar` | 900px | Sidebar becomes a header with a menu; tables switch to their compact column set |
| `mobile` | 768px | Reduced padding, simplified tables, stacked layouts |
| `small-mobile` | 480px | Minimal padding, essential content only |

### Table Column Hiding

Two independent mechanisms handle tables at narrow widths — don't conflate them:

1. **React-level column hiding.** A page tracks compactness via a media-query hook and conditionally hides the lower-priority `<th>`/`<td>` elements below the `sidebar` breakpoint. Reference implementation: `handlers.tsx`.
2. **CSS-level `table-fixed`/`table-auto` swap.** A table stays `table-fixed` with percentage-width columns (so text doesn't crop mid-word) and only switches to `table-auto` at the mobile breakpoint when every column still visible at that width is inherently bounded — short values, or values that wrap via `word-break`. Reference implementation: `shared/log-table/log-table-view.tsx`.

**Rule:** a column that's still visible at a breakpoint must either be a bounded/short value, wrap safely, or be handled by mechanism 1 (hidden outright). Never let `table-auto` apply to a table where an unbounded mono column (entity IDs, app keys, log messages) is still visible — it will push the table past the viewport and crop content mid-word.

If a table header truncates or wraps, the table has too many columns visible for that viewport — hide a lower-priority column at that breakpoint instead of shrinking further.

### Mobile Detail Pages (<768px)

Detail pages are the hardest to get right on mobile because every layer of context (header, tabs, stats strip, metadata) competes for a viewport that's only ~700px tall.

1. **Collapse metadata aggressively.** Detail metadata (source references, configuration, full stats breakdowns) hides behind a toggle by default. Only identity plus 2-3 key stats stay visible. Primary content (tables, activity feeds) must be reachable without scrolling past metadata.
2. **Stats strips show 3-4 columns max on mobile.** Strips that wrap to multiple rows create visual noise. Pick the most important stats for the mobile view; the rest lives in the collapsed detail section or a tooltip.
3. **Code blocks scroll horizontally.** Code that truncates with no way to see the rest is broken — all code blocks get `overflow-x: auto` on mobile.
4. **Prefer a bottom sheet over inline expansion on mobile.** On a 375px viewport, inline row expansion consumes the entire visible area and pushes all other rows out of view. A bottom sheet (half-viewport height, swipe to dismiss) keeps the table visible above. On desktop, inline expansion is fine when kept tight (see Inline Row Expansion below).
5. **Empty states in secondary contexts are one line on mobile.** "No logs" in `--ink-3`. The full `EmptyState` component (icon + title + body text) is for primary content areas, not expansion panels or sub-sections.

### Mobile Navigation Context

On mobile, the header (menu button, connection status, "Jump to") stays at the top of the viewport via sticky positioning, and the top bar with the time range scrolls with the page.

## Typography

The established font roles are intentional:

| Role | Family | Use |
|---|---|---|
| Display | Newsreader | Primary page titles on pages not yet rebuilt |
| Interface | Schibsted Grotesk | Navigation, controls, labels, explanations, and body text |
| Data | Geist Mono | Code, paths, IDs, timestamps, durations, and compact numeric data |

Use monospace because the content benefits from fixed-width scanning, not as a generic signal that the product is technical.

### Hierarchy

| Element | Font | Size token |
|---|---|---|
| Primary page title (apps, handlers, logs, config) | Newsreader (`--font-heading`) | `--fs-display` |
| Utility page title (e.g. config) | Schibsted Grotesk | `--fs-h1` |
| Section heading | Schibsted Grotesk, `--fw-semibold` | `--fs-h3` |
| Subsection label / table header | Geist Mono, `--fw-medium`, uppercase, `--tr-label` tracking | `--fs-xs` / `--fs-micro` |
| Body text | Schibsted Grotesk | `--fs-body` |
| Secondary text | Schibsted Grotesk | `--fs-small` |
| Stat value | Schibsted Grotesk, `--fw-medium` | `--fs-stat` |

Section headings ("handler health", "recent activity", "logs") use the interface font, semibold, not Newsreader — this keeps the serif accent reserved for page identity and creates visible hierarchy between the page title (serif, large) and section labels (sans, smaller, weighted).

- Page titles should be clearly larger than section titles.
- App and handler names should remain prominent even when they contain underscores or long identifiers.
- Reserve the smallest size steps (`--fs-micro`/`--fs-xs`) for short, nonessential labels, badges, and metadata. Never put an error explanation, primary action, or required navigation at that size.
- Use uppercase and letter spacing sparingly for short table headers and category labels.
- Prefer weight and spacing over adding many near-identical font sizes.

Adjust the type scale incrementally and validate representative dense screens before changing it globally. Current size values live in `frontend/src/global.css`'s `@theme` block — check there, not here.

## Color

Hassette uses a cool grey (navy in dark) neutral foundation with expressive semantic color.

| Role | Token family | Meaning |
|---|---|---|
| Page and chrome | `--background`, `--sidebar`, `--muted` | Quiet structure and orientation |
| Primary | `--primary` | Navigation, focus, links, and selected state |
| Success | `--status-success` | Running, healthy, and successful |
| Warning | `--status-warning` | Degraded, blocked, or attention needed |
| Destructive | `--destructive` | Failed, crashed, and error evidence |
| Cancelled | `--status-cancel` | Cancelled outcomes |
| Inactive | `--status-muted` | Stopped, disabled, unknown, or idle |
| Job | `--job` | Scheduled-job category coding |
| Listener | `--handler-listener` | Event-listener category coding |

Concrete palette values may evolve, but these semantic roles should remain stable.

### Color Rules

- Use status color consistently across shapes, badges, summaries, rows, and details.
- Pair color with text or shape; color alone must not carry status.
- Use vivid status variants for charts or small marks that need stronger contrast, not large surfaces.
- Use tinted backgrounds for selected, warning, and error regions when they improve grouping.
- Keep the primary brand/action color distinct from status colors.
- Keep brand/action emphasis and subtle highlighted backgrounds as separate visual roles (`--accent`/`--primary` vs. `--highlight-bg` — see `.claude/rules/frontend-css.md`).
- Preserve separate job and listener colors when category distinction helps scanning.
- Avoid decorative gradients, neon glow, and low-contrast gray-on-color combinations.

### Surfaces

- Page background: `--bg-page` (pale blue-grey in light, navy in dark).
- Main content: `--bg-surface` (white in light, a lighter navy in dark).
- Recessed areas: `--bg-sunken` (table headers, code blocks, input backgrounds).
- Active/pressed: `--bg-active`. Hover: `--bg-sunken`.

**The surface stack goes in one direction:** page → surface → sunken. Never nest `--bg-page` inside `--bg-surface`, or `--bg-surface` inside `--bg-sunken`. Depth should always increase inward.

### Accent Color

The accent (`--accent`, oklch hue 255, blue-purple — exposed to shadcn components as `--primary`) is used for links, active tab indicators, focus rings, primary buttons, and selected/active sidebar items.

**Accent is for interactive affordances only.** Don't use accent for decoration, emphasis, or highlighting data. If something isn't clickable or focused, it doesn't get accent color.

### Status Colors in Context

- In tables and lists: status color on the status text only, not the row background.
- In a stats strip: semantic color for non-zero values, `--ink-4`/`--foreground-faint` for zero (see Stats Strip below).
- In handler health tiles: the status dot is the indicator; the tile border stays the default `--border`.
- For the Stop action: destructive but not urgent, so it doesn't dominate the page — see Buttons below for the variant rules.

### Color Use

Color should be semantic — every non-neutral color communicates something (status, interactivity, category). Avoid purely decorative color, but don't default to near-monochrome either. An operational dashboard can carry a richer palette when each color earns its place through meaning.

The current baseline is neutrals (ink scale plus surfaces) for most content, accent color for interactive elements, and status colors where status is being communicated. This baseline is a floor, not a ceiling — richer surface tints, category-coded sections, or a warmer accent palette are all valid directions as long as color remains tied to information, not decoration.

**Test:** remove the color in your head. If the reader loses information (status, what's clickable, which category), the color is meaningful; if nothing is lost, it's decoration.

### Ink Token Contrast

The four `--ink-*` tokens form a contrast tier from most to least legible (`--ink-1` highest, `--ink-4` lowest against `--bg-surface`); check `frontend/src/global.css` for current values in both themes. Usage follows the tier, not the specific ratio:

- **`--ink-1`, `--ink-2`**: any text, any size. Primary and secondary content.
- **`--ink-3`**: safe at `--fs-body` and above. At `--fs-micro` and below, use only for non-essential text (timestamps, metadata) where reduced contrast is acceptable because the information is supplementary. Never for actionable text at small sizes.
- **`--ink-4`**: decorative only — placeholder text, disabled states, ornamental separators, muted zero-value stats. Never for text the user needs to read.

The same tier rules apply in dark mode.

## Spacing, Shape & Depth

### Spacing

Hassette uses a two-tier vertical rhythm: **group gaps** (between semantic groups) and **internal gaps** (between elements within a group).

- Use the `--sp-*` scale in `frontend/src/global.css`; reach for a half-step value only for compact or optical adjustments.
- Keep related label/value pairs tight (`--sp-2` to `--sp-3`) and separate major sections generously (`--sp-7`, between semantic groups on a page — never between siblings within a group).
- Prefer `gap` for component layout instead of ad hoc sibling margins.
- Do not reduce padding solely to fit more information if readability suffers.

**Semantic grouping:** elements that describe or identify the same entity belong in a tight group. Examples of groups (tight internal spacing): breadcrumb + title + subtitle + tab bar (page identity); a section heading + its content (e.g. "handler health" + the handler cards); a stats strip + the list or table it summarizes; a search input + the table it filters; a label + its value.

**The test:** if two adjacent elements are "about" the same thing, they're in the same group and get tight spacing. If they're about different things, they're separate groups and get `--sp-7` between them.

**Implementation:** group siblings into semantic containers and apply `--sp-7` as the gap between containers, not as a flat gap on the page-level flex/grid — a flat gap can't distinguish within-group from between-group spacing.

### Shape

- Small controls and dense rows use compact radii; standard panels, popovers, and cards may use medium radii; large rounded containers should be rare — the product should not feel soft or toy-like.
- Pills are appropriate for statuses and compact categorical badges, not general containers.

**Border radius scale** (`frontend/src/global.css`), desktop and mobile (below `--breakpoint-mobile`, 768px):

| Token | Desktop | Mobile | Use for |
|---|---|---|---|
| `--r-sm` | 6px | 6px | Badges, chips, inline code, small elements |
| `--r-md` | 8px | 8px | Buttons, inputs, default |
| `--r-lg` | 12px | 10px | Cards, main content panel top corners |
| `--r-xl` | 20px | 16px | Large modals, sheets |
| `--r-pill` | 999px | 999px | Pills, toggle tracks |

Tighter radii read as more intentional and less decorative — corners are softened without becoming a visual feature. Every rounded element uses a token, never a hardcoded value; if an element needs a radius between two tokens, use the smaller one.

### Depth

Use surface tint, borders, and restrained shadows in that order. Shadows should separate major layers or interactive surfaces, not make every section float.

**Elevation model** — every element belongs to exactly one layer:

| Layer | Background | Shadow | What lives here |
|---|---|---|---|
| Page | `--bg-page` | none | Page background |
| Surface | `--bg-surface` | `--shadow-2` | Main content area (the panel with rounded top corners) |
| Elevated | `--bg-surface` | `--shadow-2` | Stats strip, handler health tiles, config groups, dialogs |
| Sunken | `--bg-sunken` | none | Table headers, hover states, code blocks, input backgrounds |

**Fewer elevated elements read as a cleaner page.** With tables unwrapped from cards (see Cards and Containers below), a typical page has 1-2 elevated elements (stats strip, maybe handler tiles), not 3-4.

**Shadow levels:**

| Level | Token | Use for |
|---|---|---|
| shadow-1 | `--shadow-1` | Hover lift effects, mobile cards |
| shadow-2 | `--shadow-2` | Cards, the main content panel |
| shadow-3 | `--shadow-3` | Overlays: dropdowns, drawers, dialogs, "Jump to" |

**Never stack shadows.** A card inside the main content panel doesn't get shadow-2 on top of shadow-2 — the card's shadow replaces the surface context; they sit at the same visual level. An element that needs to float above a card (tooltip, dropdown) uses shadow-3.

**Hover effects:** interactive cards (handler health tiles) get a subtle lift on hover — transition to `--shadow-3` at `--t-fast`. Table rows use a background shift (`--bg-sunken`) instead of shadow; rows don't float.

The current depth system: subtle borders (`--line-1`) for rows and internal grouping, stronger borders (`--line-strong`) for table shells and important panels, small shadows for raised cards and controls, and larger shadows only for overlays, drawers, and transient layers.

## Borders and Lines

Components reference borders through the semantic aliases in `frontend/src/global.css`, not the raw `--line-*` tokens:

| Alias | Maps to | Use for |
|---|---|---|
| `--border` (Tailwind `border-border`) | `--line-1` | The default: `Card` and card-like tiles (e.g. handler health cards), the tab bar container, table rows, dividers inside a container |
| `--border-subtle` | `--line-2` | Internal separators that should nearly disappear, e.g. between stats-strip cells when the strip wraps |
| `--border-strong` | `--line-strong` | Data containers that must stand out from the page: `TableCard` and the stats strip |

Match the canonical component rather than picking a tier ad hoc — a new card uses `Card`'s border, a new data table uses `TableCard`.

**Never use a border where spacing alone would work.** If two elements are already visually distinct because of their own structure (a heading followed by a table), a divider between them adds noise. Borders are for separating things that would otherwise bleed together.

## Motion & Interaction

- Use motion to explain state changes, opening, closing, and selection.
- Keep routine transitions between `--t-fast` and `--t-med` with the standard easing curve (`--ease`) — no bouncy easing.
- Animate opacity and transforms where practical; avoid decorative movement.
- Respect `prefers-reduced-motion` — never add animation that bypasses it.
- Every interactive control needs visible hover, focus, active, disabled, and loading behavior where applicable.
- Keyboard navigation and focus order must remain usable in dense tables, tabs, drawers, menus, and master-detail views.
- Prefer progressive disclosure over showing every technical detail in the first row or card.

**Animation confirms an interaction happened — it's feedback, not decoration.** If the user didn't trigger it, it doesn't animate. Data updates are instant; user-initiated state changes get a brief transition.

| Element | Property | Duration | Easing |
|---|---|---|---|
| Hover states (buttons, rows, links) | background-color, color | `--t-fast` | `--ease` |
| Card hover lift | box-shadow | `--t-fast` | `--ease` |
| Tab active state | background, color | `--t-fast` | `--ease` |
| Drawer open/close | transform | `--t-med` | `--ease` |
| Drawer backdrop | opacity | `--t-med` | `--ease` |
| Focus ring | outline | `--t-fast` | `--ease` |
| Tooltip appear | opacity | `--t-fast` | `--ease` |

What does not animate: page transitions (no route animation), table row additions/removals (appear/disappear instantly), stats strip value changes (instant update), section expand/collapse (instant, unless it's a drawer/panel), color theme switch (instant — animating light/dark creates a flash).

## Component Language

- Standard controls, overlays, badges, tables, and cards should share consistent structure and states.
- Visual differences should represent semantic differences such as status, category, selection, or emphasis.
- Reuse established components before introducing a one-off visual treatment.
- Keep interaction behavior consistent across pages: the same control should look and act like the same control.
- Responsive changes should follow shared layout thresholds rather than isolated component guesses.

### Tables

**Column priority.** Tables must remain readable without horizontal scrolling — when the viewport narrows, hide lower-priority columns rather than shrinking every column (see Table Column Hiding under Responsive Behavior). If a table header truncates or wraps, the table has too many columns for the viewport at that width.

**Text weight in tables** — apply ink tokens to create a scannable hierarchy:

| Column type | Color | Font |
|---|---|---|
| Primary identifier (app name, handler name) | `--ink-1` | Geist Mono |
| Numeric value (run count, duration, error rate) | `--ink-1` | Geist Mono |
| Timestamp | `--ink-3` | Geist Mono |
| Status/category | semantic color | Schibsted Grotesk |
| Secondary metadata (class name, trigger type) | `--ink-3` | Schibsted Grotesk |

The reader's eye should land on primary identifiers first, then values, then timestamps.

**Table footers.** Footer text (e.g. row counts) uses muted ink (`--ink-3`) — understated by color, not size. See `components/shared/table-footer.tsx`.

**Right-align numeric columns.** Counts, durations, percentages, and rates right-align so digits and decimal points line up. Text (names, identifiers, messages) and status badges stay left-aligned; timestamps can go either way but should be consistent per table. The column header aligns with its content. All numeric values use Geist Mono so digits share a fixed width — a proportional font makes "111" narrower than "999" and breaks the vertical alignment.

### Stats Strip

**Zero-value muting.** When a stat value is zero (and has no explicit status tone), mute it — both the label and the value drop to `--ink-4`/`--foreground-faint`. This makes non-zero values pop without changing the layout. A stat with an explicit tone (e.g. an error count that's meaningfully zero-and-good) keeps its assigned color.

**Label casing.** Stats strip labels are uppercase Geist Mono with wide tracking — keep this.

**Column limits.** A stats strip should have 5-7 columns max on desktop, 3-4 on mobile. Beyond that, values compete for attention and the strip wraps awkwardly. When a strip has too many columns: combine redundant stats (e.g. count + successful count when success rate is also shown), move less-critical breakdowns into a collapsible detail section, or show the most useful single metric in the strip with the full breakdown available on expand or tooltip.

### Search Inputs

Search sits between the section heading and the table, part of the section flow — right-aligned in the same row as the section heading, or on its own line directly above the table. Search filters content below it; it belongs to the section, not to a container around the table.

### Cards and Containers

All data tables use `TableCard` (`frontend/src/components/shared/table-card.tsx`) — a scroll container that provides a structural border (`--border-strong`), radius, scroll height, and an optional footer slot. It has no shadow and no padding beyond what its children bring; it is not the decorative `Card` component.

Do not wrap tables in the decorative `Card` component (`frontend/src/components/ui/card.tsx`). `Card` adds shadow and padding for visual grouping — appropriate for stats strips, handler health tiles, config key-value groups, and empty states, not for tables.

- **`TableCard`** — all data tables. Scroll containment plus footer slot.
- **`Card`** — stats strips, handler health tiles, config key-value groups, empty states. Visual grouping with shadow.
- **Neither** — inline content (section heading + text). No container needed.

**Nesting:** avoid card-inside-card. If a section is already inside a card, separate sub-elements with borders (`--line-1`), not nested cards.

### Repetitive Lists

**Mute uniform status.** When a list of items all share the same status (all green, all running, all healthy), the status indicators become noise instead of signal. Mute the uniform state — `--ink-4` for status dots, `--ink-3` for status text — and reserve full-color status indicators for items that differ from the majority. The reader should spot exceptions, not count confirmations.

**Multi-column grids for simple items.** When list items are short (name + status, or name + value), a single-column layout wastes horizontal space. Use a two-column CSS grid above the mobile breakpoint for items that don't need the full page width — if the longest item fills less than half the content width, it should share a row.

**Compact absence.** When a section exists to surface problems and there are none, don't celebrate the absence. One line of muted text ("no issues") is enough — no card wrapper, no centered icon, no explanatory paragraph. The full `EmptyState` treatment (icon + title + body text) is for primary content areas where the user expected to find data, not for status sections reporting "all clear."

### Detail View Hierarchy

**Minimize parent context when drilling down.** When the user navigates deeper (list → detail → sub-detail), each level should reduce the parent's visual footprint — the user navigated here intentionally, and the breadcrumb handles orientation. When viewing a sub-detail, the parent-level stats strip should collapse to a compact single line or hide entirely; the current level's stats are what matters.

**Collapsible metadata.** Detail pages often show reference information (source code, configuration, file paths, registration details) alongside primary content (execution history, log output, activity lists). Identify what the user came to the page to see (usually a table or activity feed) and keep it above the fold. Reference metadata that supports but isn't the reason for the visit collapses by default, with a toggle to expand. What stays visible: identity (name, type badge, key description) and 2-3 key stats. What collapses: source code snippets, file paths, full stats breakdowns, secondary links.

**Inline row expansion** (clicking an invocation row): keep it tight — the expanded area should not be taller than 3-4 table rows; if detail needs more space, use a drawer or panel. Empty states in expanded rows are one line ("No logs for this execution" in `--ink-3`, no icon, no card). The selected-row highlight (tinted background) is the visual anchor showing which row is expanded, and only one row expands at a time.

**Drawer vs. inline expansion.** If the expanded content is just metadata (IDs, timestamps, a result status), inline expansion is fine. If it includes scrollable content (log output, stack traces) or the user might want to compare it across executions, use a side drawer or bottom panel instead — inline expansion shifts the table rows, making comparison across entries difficult.

### Buttons

- Page-level actions (Reload, Stop) sit at the far end of the title row, as pills (`PILL_CLASS` and `MAIN_PILL_CLASS` in `components/new-look/new-look-page.tsx`). Only one is filled.
- Button variants carry semantic meaning, not just visual weight. Canonical source: `frontend/src/components/ui/button.tsx`. The `*-ghost` variants are for compact toned actions, mostly icon-only: transparent at rest, tone-tinted hover.
- Neutral controls use `Button` too, never a raw `<button>` with its own styling: `ghost` (borderless, muted, highlight-tint hover) for tool buttons inside a denser surface (drawer and table headers, rows, field labels), `subtle` (the same with a resting border) for a tool button that stands alone, `link` for a text action that should read as the next step (show more, clear filters) and `link-muted` for one that should recede (reset, close); show/hide toggles take whichever fits how prominent the hidden content is. `outline` is for labelled button actions like Reload and Log in: it has its own fill and shadow. Controls that sit on a line of text take `size="inline"` so they don't change the line's height; controls that need a 44px touch target below the `sidebar` breakpoint take `touch`. A raw `<button>` is only for surfaces that don't look like buttons: table-header sort and filter controls, the config section toggle, sidebar group headers, the palette launcher, list rows, cards, and tab/pill groups.

### Tabs

A row of words with the active one underlined in blue. Canonical implementation: `frontend/src/components/new-look/tabs.tsx`.

### Code Viewer

Canonical implementation: `frontend/src/components/app-detail/code-tab.tsx` (Shiki-powered). Line numbers are muted and right-aligned; the panel's header holds the filename and "Copy path".

## Data Formatting

All timestamps, durations, rates, counts, and IDs go through the formatters in `frontend/src/utils/format.ts`; never format one of these inline. That file is the source of truth for exact output strings — the rules below are the decisions the formatters encode, not a restatement of their output.

- Use `formatDurationOrDash` (not `formatOptionalDuration`) when zero means "no data" — an average with no samples. Use `formatOptionalDuration` when zero is a real, meaningful value — a min or max duration.
- Zero counts display as `0`, not `—` or blank — a zero count is information, not absence of data. The average-with-no-data case above is the one exception.
- Execution IDs truncate to their trailing characters via `truncateId`, not the leading ones — IDs are time-prefixed UUID7s, so the shared prefix carries no information and the suffix is what distinguishes rows.
- **Identifiers are never truncated.** App names, handler names, and class names are how the user finds things — they render in full even when long, wrapping rather than clipping. Everything else (log messages, config values) can truncate as long as the full value stays reachable (hover, click-to-expand, or a detail view).

## Loading States

**Initial load** renders the shared `Spinner` (`components/shared/spinner.tsx`) until the page's primary query resolves — see the `isPending` checks in `apps.tsx`, `handlers.tsx`, and `app-detail.tsx`. There is no skeleton-loader pattern.

**Refetches** (changing the time window, filtering) keep the already-loaded data on screen; don't swap content back to a spinner once a page has rendered.

**Failures surface at the level they affect.** A failed or empty query renders `EmptyState` (`components/shared/`) with a specific title and body in the section that needed the data (e.g. "Source file not found" in `app-detail/code-tab.tsx`), and the rest of the page keeps working. Connection state lives in the persistent `ConnectionIndicator` (`components/shared/system-health.tsx`), not in per-page errors. Failed apps are status, not loading errors: they show through their status dot/badge, and the page-level `AlertBanner` (`components/layout/alert-banner.tsx`) lists every failed app with its error.

## Accessibility

- Meet WCAG AA contrast for text, status labels, controls, and focus indicators (see Ink Token Contrast above for the safe usage tiers).
- Never rely on color alone for health or outcome.
- Use semantic headings, tables, tabs, lists, buttons, and links.
- Preserve visible keyboard focus and logical reading order.
- Drawers and dialogs must trap or manage focus correctly, hide inactive content from assistive technology, and restore focus when closed.
- Truncation must preserve access to the full value through layout, title text, or a detail view.
- Loading, empty, disconnected, stale, and error states must explain what happened and what the user can do next.

## Avoid

- Generic SaaS dashboards made from interchangeable metric cards.
- Enterprise control-room language or styling.
- Home Assistant visual mimicry.
- Terminal cosplay, dark neon palettes, and excessive monospace.
- Faint grid backgrounds and decorative data visualization.
- Tiny supporting text used to manufacture density.
- Over-soft rounded containers and indiscriminate shadows.
- Dense handler layouts that expose every implementation detail before selection.
- Hiding app health or critical failures to create a cleaner composition.
- Redesigning multiple navigation or interaction models during a polish task.
- Stacking two elements at the same shadow level (see Depth above).
- Left-border accents (a thick colored border on one side of a card or row) — a recognizable AI-generated tell. Show hierarchy or emphasis with indentation, spacing, surface changes, heading weight, or full borders.
- Wrapping a table in the decorative `Card` component instead of `TableCard`.

## Protect These Patterns

These elements are working well — a change that regresses them needs a stated reason, not just an incidental side effect of something else:

- Font pairing: Schibsted Grotesk + Geist Mono, with Newsreader titles on pages not yet rebuilt.
- The 4px spacing grid — the scale itself is sound; apply it consistently rather than reaching for ad hoc values.
- Dark mode token values (`--look-*`) — the navy palette is well-calibrated.
- Status color semantics — the success/warning/destructive/muted mapping is clear.
- Card styling — the border + radius + shadow combination.
- Sidebar navigation — spacing and active-state treatment.
- The stats strip pattern — grid layout with label-above-value, zero-value muting.
- Accessibility — focus indicators, skip links, ARIA roles, keyboard support. Don't remove any of it.
- Handler health card layout — the mini-dashboard per handler.

## Evolving This Context

This document should change when an incremental improvement becomes an established convention, not for every one-off visual adjustment. Concrete implementation rules (typography, spacing, tables, color, motion, and so on) live here alongside the direction they serve — this is the one design reference for the frontend; there is no separate implementation-rules file. CSS architecture and Tailwind build mechanics (how tokens are wired into `@theme`, how shadcn primitives are aliased, lint guards) live in `.claude/rules/frontend-css.md`.

When changing the design:

1. Compare the result with the visual baseline and state why the deviation improves the user's task.
2. Test desktop and mobile behavior with realistic healthy, empty, degraded, and failing data.
3. Prefer a small implementation slice that can be reviewed independently.
4. Update this document only when the change establishes a reusable rule or replaces a baseline decision.
5. Refresh the affected visual baseline after the implementation is stable.
