---
schema_version: 1
updated_at: 2026-12-30
---

# Hassette Design Context

This document defines the durable visual and interaction direction for Hassette's web UI, and the concrete rules that apply that direction to specific UI patterns (typography, spacing, tables, color, motion, and so on). It is the single design reference for the frontend — there is no separate implementation-rules file. It is not a pixel specification or an exhaustive catalog of every CSS value; where a rule cites a token or class, that's because the token is the stable thing to reference, not because every value is pinned here.

The running frontend is the current state of every rule here, and the code is canonical for values: where a rule names a token or a component, read it there. The `--look-*` tokens in `frontend/src/styles/new-look.css` hold the colors and the font for light and dark, and `frontend/src/global.css` maps the shell's and shadcn's tokens onto them.

`design/research/2026-12-28-ui-direction/mockup.html` is the approved mock-up the pages were built from, and its CSS holds sizes and spacing. The README beside it records what was rejected and why, and the open questions. Get a mock-up approved before building a new page.

## The Look

Color and depth go on the things people read, not on the frame around them.

- One sans family throughout (`--look-font`). No serif titles. The mono family (`--font-mono`) is for names from code: handlers, services, functions, error types, event fields and file locations.
- Content sits on raised panels over a tinted page. Panels hold rows. Don't put a panel inside a panel. A picture that has to be decoded doesn't belong.
- The headline sits on a tint for the worst thing it reports: red for a failure or an app that isn't working, amber for a refused call, green when there's neither. A stopped app gets a neutral tint, whatever happened before it stopped: it was stopped or turned off on purpose, so nothing needs doing. Logs opened at a moment is tinted blue, since it reports a time rather than a verdict.
- Rows have no icons for what started a run. The words under the name say it, and a refused call says so in amber. Use `lucide-react` for new icons.
- Inside a sentence, each style means one thing. Bold is an entity. Code font on a pale blue tint is a name from code. A handler that titles its own row, in the handler table or on a run in Activity, is bold instead, since the row is about it. Values, times, and True or False are plain text. The change that triggered a run ("**Stair motion off → on**") is bold as a whole.
- Leave out the tint where nearly everything is a name from code, such as a run's list of calls or the details under a handler. The big headline uses the page's own font throughout.
- Show an entity by its friendly name, in bold. Its entity id stands in, in code font, only when Hassette has no name for it. An opened handler gives the id beside the name.
- Say what kind of thing a name from code is when it isn't an entity: "**Hvac**'s `current_temperature` attribute changes", "any entity matching `sensor.*temperature*`".
- Say "entity", not "device". Handlers also react to attributes, services and events, and an entity isn't always a device. A trigger is described by what happens ("Home Assistant connects"), so it needs no word for what kind of thing it is.
- Green marks what worked: finished runs and accepted calls. Blue marks what's selected and the main button.
- Red is for failures and amber for refused calls, in every place that mentions them.
- Color comes from the `--look-*` tokens, never a literal value. A new one is added there for both themes.
- Color isn't reserved for problems. Use it where it helps someone scan, and pair it with text or shape so it never carries meaning alone.
- Light is the default. Dark is navy, not grey, and follows the same rules. Text meets 4.5:1 in both, including on selected rows.
- Tabs are a row of words with the active one underlined in blue.
- Spacing sits between roomy and compact. The headline stays clearly the largest thing on the page.

## Every Page

People come here because something happened that shouldn't have, or something didn't happen that should have. Each page answers that before it reports general health.

- The page opens with a short headline that answers "what's wrong here?", and one smaller line of detail. Failures come before refused calls. With neither, it says nothing failed in the time range.
- Failed and timed-out runs are failures. A call that got no answer or was never sent counts with refused calls. Cancelled and skipped runs, and calls still waiting, are neutral.
- One time range covers the whole page, headline included, except on Apps: there it covers the problems, while each app's last action shows whatever the range, with its date. The calls a search lists follow the range too, and their heading says which it is. The control sits in a bar above every page, in the same place, and no page adds its own. Config, Account, and an app's Config and Code tabs leave it out, since nothing on them depends on it.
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
- Wording follows `.claude/rules/ui-wording.md`. Labels are plain nouns: Activity, Trigger, Filter, Logs. An event that a filter stopped "did not pass filter", and the reason reads "`is_dark` was False".
- The headline never claims more than Hassette recorded. When some runs may be missing and nothing else is wrong, it's amber and says "found": "No failures found", "No problems found". A finished run and an accepted call don't prove anything moved.

## Apps

- This is where someone starts when something is wrong, and it's the only list of every app. It does both with one flat table: no groups, no app hidden, and no app listed twice.
- The headline counts the apps with problems and names each one as a link, with what's wrong: a failure or refused call in the time range, or an app that failed to start or needs a restart. An app that `only_apps` or `--app` leaves out counts as stopped, since someone chose that, and the detail line counts those apart. What a stopped app or instance did before it stopped doesn't count. Past the first few names it links to the Problems filter. The detail line counts what's running and stopped and says when Hassette last restarted. When history was lost in the range, or that couldn't be checked, the headline is amber even with no problems found, because a failure may be missing.
- When Hassette was down for a while in the time range, or lost Home Assistant for as long, a strip under the headline says from when to when. Either way apps missed what happened, and no app's row can show that. Only the latest one gets a strip, and an ordinary restart or a brief drop doesn't. It goes away 24 hours after the outage ended, whatever the range, and its × hides that outage in this browser on every page that has the strip. An earlier outage doesn't take its place. Activity on Diagnostics still lists them all. While Home Assistant is still gone, the top bar says so instead. A loss that Hassette stopped during ends there, and the strip says that rather than that Home Assistant came back.
- When a config file or app file was saved but isn't in use yet, a strip under the headline names the files and has its own Reload changed button. On Apps, the one at the top goes away while the strip shows, so there's only ever one. It names files, not apps, because Hassette can't tell which app a config edit is for until it reads the file. It shows only where someone edits, reloads and checks: Apps, an app's page and Config.
- Each row says the app's status, its last action and when that was. The last action is the latest run that made a call or failed, whatever the time range, or "No calls" with the time of the latest run. A problem takes the place of the status and the last action. The full error is on the page the row opens.
- An app with several instances has its own row, which counts how many are running, and a line under it for each instance with its own status and last action. A problem recorded by an instance that no longer exists goes on the app's row.
- "Status" filters by Problems, Running or Stopped. An app matches when any of its instances does, and only those instances are listed. "Sort" is by name, the default, or by status: problems, then running, then stopped. An app with several instances sorts by its worst one.
- A row opens App Detail with the run it describes already open. Activity lists that run even when it would normally leave it out: a routine interval run, or one from before the time range.
- Search matches app and instance names and what they did. It also lists recorded calls to any entity whose name matches, for someone who knows what changed but not which app did it. Those rows say what triggered the run, and flag a refused call. When nothing matches, a line names the range the calls were searched in.
- An entity, area or other target picked in Jump to is a filter of its own, shown in the filter row and cleared by pressing it. Its calls take the place of the table, since the pick names one target and a search can match several.
- An app page's link back returns to Apps with the filters, sort and search it was last shown with.

## App Detail

- The headline or its detail line names the handler that failed or was refused.
- A stopped app's headline says it's stopped, or why it isn't running. The detail line has what the headline would otherwise say. If that's a failure or refused call, it's likely why someone stopped the app, and the traceback link stays.
- For a failure, the headline also says how many of that handler's runs failed ("3 of 120 runs failed"), unless it was the only run, and links to the traceback.
- When Hassette was down or had lost Home Assistant for a while in the time range, the same strip as on Apps follows the headline.
- When saved files aren't in use yet, the same strip as on Apps sits above the tabs, so it shows on Code and Config too.
- An app is a collection of handlers and jobs. A table gives each handler or job method one row: its name, what triggers it in plain words, what its last run did, and when. A job also shows its next run. The last run says what it called, or "No calls". A failure or refused call in the time range takes its place, with a count.
- A trigger with many entities is shortened: it names two, then counts the rest. The change it waits for is part of the sentence ("changes to on"). Other filters aren't mentioned until the row is opened. The opened row lists every trigger and filter, the file and line, and a link to the code. For a job it lists each scheduled job with its next run and a "Run now" button.
- Picking a handler also filters Activity to it, the same as choosing it in the Handler dropdown.
- An event filter names the field it checks ("`command` is tv_popup").
- "Activity" follows, newest first, filtered by handler, by what happened, and by search. Every run gets a row, except routine ones and repeats. A routine run is an interval job's run that succeeded with no call refused, whether or not it made calls. Those are counted in one line above the list ("19 successful `x` runs hidden. Show"), and its link picks the handler. They get rows like any other run once someone picks a handler, picks something in Show, or searches. Near misses get rows too, and so does each Hassette restart, since it explains a gap. Restarts stay in the list when a handler is picked.
- The same failure over and over is one row with a count ("failing_job failed 77 times"), at the time of the latest, and it says when the first was. Quick repeats of any other run share a row marked ×2. Either opens on the latest run, with First, Previous, Next and Latest to step through the rest one at a time. Don't list their times: a long list of times says nothing about which one to open. A run that a link names gets its own row, already open.
- A near miss is an event whose change matched but which a further condition stopped. It gets one line, "did not pass filter", so runs that did something stand out. Other mismatches aren't shown: they happen all day and there's nothing to do about them.
- A run's row shows its trigger and how many calls it made. The calls themselves are only in the opened run, so nothing repeats.
- With no run chosen on the way in, the newest failed or refused run starts open. With neither, none does.
- What someone is reading doesn't change until they ask. An open run stays open and stays the one shown when something else fails or it fails again, and only the count grows. Latest goes to the newest and follows new ones from then on. A new time range starts over: each row the reader opened goes to its latest run, and if they hadn't opened or closed any, the newest problem opens.
- Opening a row shows its trigger, what it logged, and its calls to Home Assistant with each answer. A call leads with the action, then "on" and its entities one per line. A call on nothing in particular leaves that out. Refused calls come first. A near miss opens to its trigger and the filter that stopped it.
- The Code tab shows the app's file with line numbers, its name and a "Copy path" button. A "Go to a handler" dropdown lists the app's handlers and jobs with their lines, and picking one scrolls to where it's registered and marks that line. "View code" in an opened handler goes to the same place.
- An app with one instance says nothing about instances. With several, the status line says how many are running and what each other one is doing ("2 of 3 running. kitchen is stopped."), and the Instance dropdown marks each one that isn't running. "since" appears under All only when all are running and each start is on record, giving the last one's.
- Under All, the buttons say their scope ("Reload all", "Stop all"), and Start is offered for whichever aren't running and can be started, named ("Start kitchen", "Start 2 not running"). Stop asks first and names what it will stop. Reload leaves a stopped instance stopped, so when one is, the button counts or names only the ones it will reload. With one picked, the buttons, their accessible names and the question are about that instance.
- A failure on several instances lists each one that failed with its reason, then the ones that succeeded.
- Debug capture follows the same scope. When only some instances are capturing, the button turns it on for the rest and the page names the ones already on, so one press never turns another instance's capture off.
- The picked instance stays across tabs. A job that exists on several instances says which one each "Run now" runs.
- The tabs are Activity, Logs, Code and Config. Logs is the Logs page for that app: its headline, which counts only this app and names the handler the latest line came from, then the list with no App dropdown. There is no site-wide list of handlers, since each app's page lists its own.

## Logs

- The headline counts the errors in the time range, or the warnings when there are no errors, and says where the latest came from. It's red for errors, amber for warnings, green for neither. A link filters the list to them.
- A line shows its time, the app and the whole message, wrapped, so nothing has to be opened just to be read. The app sits beside the message, and above it on a phone. Info is nearly every line, so only Error, Warning and Debug are named.
- The dropdowns are App, Handler, Level and Sort, always all there. Handler covers scheduled jobs too, as it does on App Detail. Once an app is picked, each line shows its handler in place of the app.
- Sort offers newest first (the default), oldest first, level with the worst first, and app, or handler once an app is picked. Sorted by time, the list splits by day. Sorted by level or app, it splits under those headings, newest first in each, and lines from an earlier day say so.
- Hassette's own warnings and errors are listed with everyone else's. Its info lines, and all debug lines, are counted in one "Not listed" line, and each count is a link that lists them.
- Opening a line shows its traceback, the function that wrote it, the file and line, and links to its run and to the logs around that time. The function's name comes with what it is: Handler, Scheduled job or Startup hook.
- While a line is open, new lines wait behind a "Show 2 new lines" link, so the list doesn't move under the reader.
- "Logs around this time", from a run or a line, opens Logs at that moment: every app's lines for five minutes either side, quiet ones included, with that run's own lines marked in blue. A link at each end adds five more minutes. No time range is selected then, one link goes to the latest logs, and another goes back to the run when that's where the reader came from. It always opens newest first with no filters.

## Config

People come here to check what Hassette is running with, usually after changing something. The page is read-only.

- The headline says whether Hassette is using the latest edit. Red is for an edit it rejected: it names the file and the mistake, says Hassette kept the older settings, and says what won't work until it's fixed. Amber is for a change that needs a restart. Otherwise there's no headline, only a quiet line saying when the settings were last read and how many are overridden. An edit Hassette hasn't loaded gets the same strip as on Apps, and the quiet line then doesn't claim the latest settings are in use.
- Two lists follow, "Overrides" and "Defaults". Overrides comes first and is always open, because few settings are ever changed. A setting that was set to its default goes in Defaults, with a note saying where it's also set. Each row shows the value, with the default under it. A change that needs a restart shows the value in use, with the new one under it in amber.
- Defaults are in closed groups that share the names of Diagnostics' parts where they cover the same thing (`src/hassette/parts.py`). Each group says what it holds and how many settings. A setting's group, plain name and one-sentence description come from the config schema (`hassette/config/setting_ui.py`).
- A setting goes by a plain name. Opening it shows what it does, its name in the file, where it was set if anything set it, and the values it accepts when there are only a few. A default doesn't say that it's a default, since the list already does.
- One search covers every setting by plain name, official name, description and value, and opens each group with a match. While searching, one "All settings" list replaces the other two. When only the official name matches, the row shows it.
- A value reads the way a person would say it: "12 hours", "On". A value that comes from another setting says which: "INFO (from Log level)". A secret says "Set, hidden".
- An app's Config tab uses the same two lists, without groups or a headline. Its settings go by their names in code, since the app's author chose those, with the author's description under each. A setting the app requires has no default, and goes in Overrides. An override says where it was set only when that isn't the config file. One set to its default goes in Defaults with a note, and a level the app leaves unset shows what Hassette uses.
- When an app's instances have different values for a setting, its row lists each instance with its own. Otherwise the value appears once.

## Diagnostics

This page is about Hassette itself: is it working, and was it working when something went wrong? An app that failed to start belongs to Apps, whose headline names it, so it isn't repeated here.

- There are two tabs. Overview says what's wrong and what happened. Details holds the counts behind it.
- The headline says Hassette is working normally, or names the problem and what it means for apps. Red is for a part that isn't working now, amber for history that was lost and for a while when Hassette was down or had lost Home Assistant, which the headline gives the times of. Both count alike, from the same length, because apps miss what happened either way. 24 hours after an outage ended, the headline goes back to normal, and Activity still lists it. The length in Activity is the minutes between the clock times, so it agrees with the headline. The detail line says how often it lost Home Assistant and restarted in the time range.
- The part with a problem comes next, already open. Then "Activity", then every other part.
- "Activity" lists restarts, lost connections, services that failed, and records that weren't saved, newest first and split by day. Each says how long it lasted. Opening one says what the reader would have missed, and links to the logs around that time.
- Services are grouped into parts by what they do (`src/hassette/parts.py`). Each part has one line saying what it does. Opening it shows the services' code names, any error, and a "See details" link to its counters.
- A freeze is one slow piece of code holding everything else up. Say "froze", not "stalled" or "blocked". Freezes are listed in Details only, unless one lasts a second or longer, which also gets a row in Activity.
- Details lists what Hassette lost or failed to do, under the same parts, including counters at zero. Counters that lose the same thing for different reasons share a row. The row says what its count means for the reader, and one above zero opens to the reasons and the times. Amber marks a count above zero. A freeze only made things late, so it's never amber.
- Leave out anything Hassette skips on purpose or that fixes itself, such as a browser that fell behind and reconnected.
- Counters that belong to one handler or job, such as triggers skipped because it was still running, go on App Detail with that handler.
- When Hassette can't reach Home Assistant, the top bar says so on every page. That's separate from the browser losing Hassette.
- Status comes from the running process and history from the database, so the page still says what's wrong when the database can't be read. "Working normally" waits for the database to answer.

## Account

- The headline says how you got in: "Logged in as jess", or "No login needed here" behind a trusted proxy. It has no failures to report, so it's always neutral.
- "Log in" and "log out" are the verbs everywhere. A token is "created" and "revoked", and the add-on's is "replaced".
- A new token's value is shown once, under the form that made it, until the next one is created or the page is left.
- Revoking and replacing ask first, and the question says what stops working.
- Login and setup are full pages with one centered card, outside the sidebar and top bar.

## Jump to

- "Jump to" sits in the top bar on every page, with only the connection dot after it, and opens with Ctrl+K or Cmd+K. On a phone it's a search icon at the far end of the header, after the connection status, with the menu button at the other end.
- It finds apps, handlers, scheduled jobs, the entities apps called, pages, and actions such as "Reload changed apps". Before anything is typed, it lists the pages and actions. Enter picks the first match and Esc closes it.
- An entity gets one line however many calls it had, with the count: "Stair ceiling, 7 calls in the last 24 hours". The count follows the selected time range, or on Config the one last selected. Picking it opens Apps showing exactly those calls. The calls themselves aren't listed in Jump to.
- A handler or job opens App Detail with that handler picked.
- A reload started here says "Reloading…" until it ends, since Jump to has closed by then.

## Shared Pieces

Each of these exists once, in `frontend/src/components/new-look/` unless another path is given. Use it as it is, and extend it rather than writing a second one.

| Piece | Component | Used on |
|---|---|---|
| Page frame and header buttons | `new-look-page.tsx` | Every page |
| Headline with its tint and detail line | `headline.tsx` | Apps, App Detail, Logs, Config, Diagnostics |
| Raised panel, and the "nothing matches" panel | `panel.tsx` | Every page |
| Row with a name, lines under it and a status, all one link | `row.tsx` | Apps (calls to an entity) |
| Table whose rows go somewhere or open, and the classes that make a whole row clickable | `clickable-table.tsx` | Apps, App Detail |
| Whole row as a link, or as a button that opens it, with text that can be selected | `useRowLink` in `row.tsx`, `row-toggle.tsx`, `utils/text-selection.ts` | Apps, App Detail, Logs, Config, Diagnostics |
| Strip for a while when Hassette was down or had lost Home Assistant | `outage-strip.tsx` | Apps, App Detail |
| "Edits that aren't in use" strip | `unread-edits-strip.tsx` | Apps, App Detail, Config |
| Dropdown for filtering, sorting or going to a handler | `dropdown.tsx` | Apps, App Detail, Logs |
| Search box and filter row | `filter-row.tsx` | Apps, App Detail, Logs, Config |
| Row that opens in place | `open-row.tsx` | App Detail, Logs, Config, Diagnostics |
| "Not listed" line | `not-listed.tsx` | Logs, and App Detail's Logs tab |
| Log list | `components/logs/log-view.tsx` | Logs, and App Detail's Logs tab |
| "Logs around this time" link | `logs-around-link.tsx` | App Detail, Logs, Diagnostics |
| Setting row | `setting-row.tsx` | Config, and App Detail's Config tab |
| Entities, names from code and what a run did | `run-text.tsx` | Apps, App Detail |
| A docstring's description | `rst-text.tsx` | Config, and App Detail's Config tab |
| Status dot | `dot.tsx` | Apps, App Detail, Logs, Diagnostics, top bar |
| Traceback and other preformatted blocks | `traceback.tsx` | App Detail, Logs, Diagnostics |
| Text link | `text-link.ts` | Every page |
| Tabs | `tabs.tsx` | App Detail, Diagnostics |
| Top bar: time range, link back, "Jump to" | `components/layout/top-bar.tsx`, `back-link.tsx` | Every page, with the time range left out where nothing depends on it |
| Sidebar, or the menu and search icon on a phone | `components/layout/sidebar.tsx` | Every page |

## Brand Personality

Hassette should feel calm, precise, trustworthy, and crafted. It is technical without pretending to be a terminal, and operational without resembling an enterprise control room.

## Domain Language

The visual system should reflect Hassette's actual domain:

- Apps are registered runtime units with lifecycle and instance health.
- Handlers react to events; jobs run on schedules or triggers.
- Runs succeed, fail, skip, cancel, time out, or encounter backpressure.
- Health combines current state with recent behavior.
- Time windows change the evidence being inspected.
- Logs, source, configuration, and tracebacks explain outcomes.
- Disabled-autostart apps remain useful configuration evidence. Removed apps leave the lists; their history stays reachable from a direct link.
- Home Assistant is a connected external system, not the visual model for this UI.

Use this vocabulary in labels and explanations. Prefer `app`, `handler`, `job`, `run`, and `instance` over organizational or infrastructure metaphors. The code and API say `execution` for a run and `listener` for a handler's registration; pages don't.

## Signature Pattern

Hassette's signature interaction is the **evidence trail**:

1. A health summary identifies an exception.
2. The exception leads to the relevant app, handler, or job.
3. The detail view shows the latest outcome and run history.
4. The user can reach the error, log line, source registration, or configuration that explains it.

This trail should be visible in page structure and links, not only available through search. Error summaries should lead somewhere useful. Detail views should keep context while revealing evidence progressively.

## Design Principles

### Lead With Health

Connection state and app health should be understandable at a glance. The far end of the top bar keeps the connection status visible: a dot, with words only when something is wrong. The Apps headline names failed apps. No banner repeats them on other pages.

### Make Exceptions Louder

Healthy states should be calm. Failures, degraded states, timeouts, and blocked apps should interrupt that calm with clear status color and plain-language context. Do not make every healthy item compete for attention.

### Keep Evidence Connected

Place the explanation near the status it explains or provide an obvious next step. Preserve context when moving from an app to a handler, run, log entry, source location, or configuration value.

### Be Dense, Not Tiny

Keep useful information together, but do not achieve density through unreadably small type or compressed controls. Create hierarchy with grouping, alignment, type weight, spacing, and selective disclosure.

### Improve In Place

Prefer small, reviewable improvements to the established screens. Reuse existing navigation and interaction models unless changing them solves a demonstrated problem.

## Responsive Behavior

Responsive design should adapt the task rather than shrink the desktop screen.

- Below the `sidebar` breakpoint, the sidebar becomes a header whose menu button opens the pages, with reliable focus management and dismissal. The header stays at the top of the viewport, and the top bar with the time range scrolls with the page.
- On a phone, prioritize connection state, current app health, recent failures, and the next useful action.
- A row stacks rather than scrolling sideways. Nothing that matters is hidden on a phone.
- Code blocks and tracebacks wrap or scroll inside their own box; the page never scrolls sideways.
- Interactive targets should meet `--sz-touch` where touch input is expected.

Breakpoints are registered in `frontend/src/global.css`'s `@theme inline` block and mirrored as `BREAKPOINT_*` constants in `frontend/src/hooks/use-media-query.ts` (`check-breakpoint-drift` catches drift between the two).

## Spacing, Shape and Depth

- The headline sits closest to what it describes, and sections are separated by more space than the things inside them (`SectionHeading`, `DayHeading`).
- Prefer `gap` for component layout instead of ad hoc sibling margins.
- A page has two levels: the tinted page and the raised panels on it (`--look-raise`). Popups and dialogs float above both. Never stack shadows.
- Pills are for header buttons and statuses, not general containers. Panels and controls take the radius their shared component gives them.
- Don't use a border where spacing alone would separate two things. Inside a panel, rows are separated by `--look-line`.

## Motion and Interaction

- Use motion to explain opening, closing and selection, and only when the user caused it. Data updates are instant, as is switching theme.
- Keep transitions between `--t-fast` and `--t-med` with `--ease`, and respect `prefers-reduced-motion`.
- Every interactive control needs visible hover, focus, active, disabled, and loading behavior where applicable.
- Keyboard navigation and focus order must remain usable in tabs, menus, lists and dialogs.

## Components

- Standard controls and overlays come from `components/ui/` (shadcn) or the shared pieces above. The same control looks and acts the same everywhere.
- A page's actions sit at the far end of its title row, as pills (`PILL_CLASS` and `MAIN_PILL_CLASS`). Only one is filled.
- Other buttons use `Button` (`components/ui/button.tsx`), whose variants carry meaning: pick by what the action does, not by how heavy it looks. A raw `<button>` is only for surfaces that don't look like buttons, such as list rows, tabs and text links.
- Stopping something asks first, and the confirm button is the destructive variant. "Reload all" asks too, in "Jump to" as well.
- The Code tab (`components/app-detail/code-tab.tsx`, Shiki-powered) shows muted, right-aligned line numbers, with the filename and "Copy path" in its header.

## Data Formatting

- Times of day and days go through `frontend/src/utils/day-time.ts`; counts, lists of names and set lengths of time through `frontend/src/utils/format.ts`. A measured length, such as an outage, is rounded by `frontend/src/components/diagnostics/words.ts`. A status is named by `STATUS_WORDS` (`frontend/src/utils/status.ts`) and a log level by `LOG_LEVELS` (`frontend/src/utils/log-levels.ts`). A run's trigger and calls are put into words by `frontend/src/utils/run-description.ts`, and a setting's value by `frontend/src/utils/setting-value.ts`. Don't format any of these inline.
- A zero count is information: show `0` or say there was none.
- **Identifiers are never truncated.** App names, handler names, and class names are how the user finds things. Anything else cut short stays reachable in place.

## Loading, Empty and Error States

- A page shows `Spinner` until its main query answers. A refetch (a new time range, a filter) keeps what's on screen.
- A failure shows at the level it affects, as `ErrorAlert` or in the headline, and the rest of the page keeps working.
- A failed refresh never takes away what's already loaded. The error goes above it, and replaces the page only when nothing has loaded.
- A list with nothing to show says so in `NothingMatches`, in a sentence about what was asked for.
- Connection state lives in the top bar, or a phone's header (`components/shared/system-health.tsx`), not in per-page errors. Failed apps are status, not loading errors: the Apps headline names them. The banners (`components/layout/alert-banner.tsx`) are for a rejected config edit and degraded telemetry.

## Accessibility

- Meet WCAG AA contrast for text, status labels, controls, and focus indicators in both themes, including on selected rows.
- Never rely on color alone for health or outcome.
- Use semantic headings, tabs, lists, buttons, and links.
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
- Stacking two elements at the same shadow level.
- Left-border accents (a thick colored border on one side of a card or row) — a recognizable AI-generated tell. Show hierarchy or emphasis with indentation, spacing, surface changes, heading weight, or full borders.
- A panel inside a panel.

## Evolving This Context

This document should change when an incremental improvement becomes an established convention, not for every one-off visual adjustment. CSS architecture and Tailwind build mechanics (how tokens are wired into `@theme`, how shadcn primitives are aliased, lint guards) live in `.claude/rules/frontend-css.md`.

When changing the design:

1. Compare the result with the screenshots in `docs/_static/` (`docs/screenshots.yml`) and state why the deviation improves the user's task.
2. Test desktop and mobile behavior with realistic healthy, empty, degraded, and failing data.
3. Prefer a small implementation slice that can be reviewed independently.
4. Update this document only when the change establishes a reusable rule or replaces a baseline decision.
5. Refresh the affected visual baseline after the implementation is stable.
