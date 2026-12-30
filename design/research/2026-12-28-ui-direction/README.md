# UI direction: Apps, App Detail, Logs, Diagnostics and Config

**Date:** 2026-12-28
**Status:** All five pages and every App Detail tab are approved, in light and dark, and were reviewed side by side on 2026-12-29. Not built.

`mockup.html` shows the pages with made-up data. Adding `#detail`, `#logs`, `#diagnostics` or `#config` to its address opens that page first. Open it in a browser. The rules it settled are in `design/context.md`, Target Direction. This file records what was tried and why, so a later session doesn't reopen it.

## What the pages are for

People open the UI for one of two reasons: something happened that shouldn't have, or something didn't happen that should have. The pages have to answer that before they report general health.

## Structure: what was chosen, and over what

| Question | Chosen | Rejected |
|---|---|---|
| Overall approach | A large plain-language headline | Weekly history strips per trigger; a shared timeline chart (its meaning wasn't clear at a glance); progress meters in dense rows |
| Headline length | One short sentence, details in a smaller line under it | Everything in one long sentence, which ran to five lines in the complicated cases |
| What a line stands for on App Detail | One handler or job method, because each one does work and can fail by itself | One sentence per app, which hid what each trigger does |
| Line layout | Name first, trigger in words under it | "When this, run that" as a sentence, which put the name in a different place on every line |
| What the App Detail headline reports | Failures, then refused calls | When the app last ran, which was usually a routine interval job |
| Order of the Apps list | What ran last, split by day, because people start from a time, not an app name. A Sort dropdown gives A to Z, for when a fixed order helps | A to Z as the only order; names only in two columns, which was short but didn't say what an app did |
| Which run an Apps row describes | A Run dropdown: the last action (made a call or failed), or the most recent run | One run picked by a rule, which a reader would have to know about |
| Words for what a run did | "Called light.turn_off on Stair ceiling", and "Made no calls" | "Asked for"; "Sent"; the call with no verb; "Did nothing", which claims more than Hassette records |
| Where an Apps row says what was called | On its own line, starting with the handler | At the end of the trigger's sentence, where the device that triggered the run and the one it acted on ran together |
| What an Activity row says about calls | How many | The action and device, which repeated what opening the row shows |
| Filtering Activity | Handler and Show dropdowns, and a search | A row of buttons with counts, which was crowded and hid where a label ended and its count began |
| An event a filter stopped | "Did not pass filter", one line | "Turned away" and "said no"; a second line with the reason, which repeated what opening it shows |
| Changes no handler listens for | Not shown | A count under Activity, which raised a question and gave nothing to act on |
| Long triggers | Two devices, then counts, with the full list one tap away | Written out in full, which was hard to read past two or three devices |
| A call in an opened run | The action first, then its devices | The device first with the action and entity id under it, which made the two hard to tell apart and named the device twice |
| Choosing the run and the order on Apps | Two dropdowns above the list, as on Logs and App Detail, though the search then needs its own line on a phone | Two switches, which no other page had and which had to fold into a "View" dropdown on a phone |
| Finding a run or a job by handler | App Detail | A site-wide Handlers page, which went unused |

### The pages side by side

| Question | Chosen | Rejected |
|---|---|---|
| The list of events on Diagnostics | "Activity", as on App Detail | "What happened", a second name for the same kind of list |
| Logs' headline when there are warnings but no errors | Counts the warnings | "No errors", which read as good news on an amber tint |
| Where "Jump to" goes | The end of the top bar on every page | Only the keyboard shortcut, which nobody would find on a phone |
| Devices in "Jump to" | One line per device, which opens the Apps search | Leaving them out; a line per call, which would fill the list |
| Finding a handler in the Code tab | A dropdown that goes to the line | Today's marked lines with a tooltip, which can't be used on a phone |
| What the Code tab's header shows | The file name and "Copy path" | Today's "Source" and "read-only" labels and line count, which didn't help anyone |

### Logs

| Question | Chosen | Rejected |
|---|---|---|
| Where a line's app goes | Beside the message, which fits about twice as many lines on a desktop screen | Above the message |
| Sorting | A Sort dropdown, which works the same on a phone and splits the list under headings | Newest first only; sorting by column heading, since the list has no column headings |
| Choosing columns | Not offered: the row holds what's needed to scan, and opening it shows the rest | Today's column picker |
| Reading one line | It opens in place | Today's side drawer |
| The level filter's name | "Level" | "Show", which was overlooked |
| The Handler dropdown | Always there | Only once an app was picked, which hid that it existed |
| A function's name in an open line | Says whether it's a handler, scheduled job or startup hook | The bare name, which didn't say what it was |
| Hassette's own warnings | Listed | Hidden behind an "all framework lines" switch, as today |
| Logs for one run | The moment it ran, with every app's lines and the run's own marked | Only the run's lines, which App Detail already shows in the opened run |

### Diagnostics

| Question | Chosen | Rejected |
|---|---|---|
| What the page opens with | A headline, then the part with a problem | Today's row of seven numbers, which didn't say what any of them meant |
| Listing the services | Eight parts, named for what they do | All 23 by code name, which didn't say what stopped working |
| Where the parts go | After Activity | Before it, where eight rows of "Working" pushed the history down the page |
| Apps that failed to start | Only on Apps | Here as well, as today |
| Freezes | In Details, with long ones also in Activity | All of them in Activity, or counted above it: on a live install they rarely had any effect |
| The word for them | "Froze" | "Stalled", which needed explaining |
| Showing every counter | A Details tab | Only the ones above zero; a separate page; a side pane |
| What Details leaves out | Work skipped on purpose, and browsers that reconnected | Every counter in the code |
| Counts over time | Stored per 5 minutes, so they follow the time range | Totals since the last restart, which couldn't say when |

### Config

| Question | Chosen | Rejected |
|---|---|---|
| What the page opens with | Whether the latest edit is in use | Nothing, as today, where a rejected edit shows only in the log |
| Order | Overrides, then the defaults | Every setting in its group with the overrides marked, which spread a handful of settings over nine groups |
| Names of the lists | "Overrides" and "Defaults" | "What you've set" and "On their defaults", which weren't familiar words |
| A setting's name | The plain name, with the official one when opened | Both on every row, which was more to read than it was worth |
| A default's details | What it does and its official name | A line saying it isn't set anywhere, which repeated the list's heading |
| Groups | By what they're for, matching Diagnostics | The sections of `hassette.toml`, some named after internals |
| An app with several instances | One list, with each instance's value where they differ | A separate list per instance, which repeats most settings |

## Look: what was chosen, and over what

| Question | Chosen | Rejected |
|---|---|---|
| Font | Schibsted Grotesk | Figtree, Source Sans, Atkinson Hyperlegible, Inter, Instrument Sans |
| Neutrals and accent | Cool greys, with blue for what's selected | Greys alone, which made the selected item easy to miss; neutral grey; warm grey; an all-grey tinted page |
| Where color goes | Tinted headline, icons by what starts a row, green for what worked, a filled main button | Color only for problems, which looked flat and muted; a deep blue sidebar |
| Names inside a sentence | Code font with a pale tint for names from code, bold for devices, plain for values | All one style; bolder text only; code font with no tint; bold and code font mixed among values |
| Depth | Raised panels on a pale blue page | Flat white with hairlines |
| Spacing | Medium | Roomy, which fit 4 app rows on the first desktop screen where medium fits 7; compact, which fit 10 but made the headline too small to stand out |
| Dark mode | Navy | Near black, where panels were hard to tell from the page; a softer slate, which looked muted |

## What real data changed

The pages were tested against a running instance with about 70 app instances.

- A handler registered once for "up" and once for "down" records a miss on one registration every time the other runs. Listing every miss buried the useful ones, so only near misses get a row.
- One app had over 1,700 interval runs in a day. Those are counted in one line, and listed only when someone filters or searches, so a timer that changed a device can still be found.
- 35 of the 69 instances had one handler or job. The largest had eight.
- Apps that run on a short timer were always at the top of a newest-first list, so the first version moved them to their own group. The last-action view replaced that group: a timer run that makes no calls no longer counts. Timers that make calls all day still lead the list, which is accepted.
- An app's newest run is often not the useful one. A run that called Home Assistant says more than a later one that made no calls, and runs caused by Hassette starting rarely say anything. The last-action view covers both without a rule about what caused a run.
- Of 109 handler lines, 90 had one trigger and 19 had two to six. The longest had four devices with four filters each.
- Over a week, 26,092 runs made calls, and 99.5% of them touched two devices or fewer. That's why a row names two.
- 5 of 127 handlers had more than one kind of trigger. Their icon comes from the first one listed, since the text spells out all of them.
- Over a day, that instance logged 2,508 lines from apps and 189 from Hassette. Five were errors and 12 were warnings, so the headline counts those and the list names only what isn't Info.
- 92% of the runs that logged anything wrote a single line, so a run's own lines rarely explain it. That's why "Logs around this time" shows every app.
- The busiest five minutes had 64 lines, so five minutes either side stays readable.
- The longest message was 347 characters, and 37 passed 120. None had a line break. Wrapping them in full costs little.
- In a week, that instance restarted 27 times and froze 92 times, for 0.7 seconds at most. No service failure is recorded, because Hassette doesn't store them.
- That instance's `hassette.toml` sets four of Hassette's 100 settings. Most of its 55 apps set one or two of their own, and one sets 15.

## Still open

- **Gone quiet.** An app can report no failures while a handler that usually runs has stopped firing. The page shows the old date but doesn't point it out.
- **Names Hassette can't put into words.** A lambda has no name, so its filter can only say "a value" or "passes a lambda".
- **From a device to its history.** Linking a device in an opened run to its Home Assistant history is #5256, for after the page ships.
- **What isn't real in the mock-up's Logs:** Copy, the time ranges, and "Open this run" for any app but the one the Situation switch picks.
- **What isn't shown in the mock-up's Diagnostics:** a freeze of a second or longer, and Hassette still starting up.
- **What isn't final in the mock-up's Config:** most plain names and descriptions, which still come from the code. An app's settings while it isn't running aren't shown, and neither is an app's rejected setting.
- **Headline wording** for each situation (never ran, stopped, cut off from Home Assistant) is settled in spirit, not word for word.
- **Button icons are inferred** from the entity's domain (`event`, `button`, `input_button`). Home Assistant also uses `event` for things like doorbells, so those get the button icon too.
- **What the backend doesn't serve yet:**
  - for App Detail: app and connection changes (#4084), refused calls counted on the run, conditions as a list instead of one joined sentence, the entity's own history around a run, and the field an event filter checks (#5060)
  - for both: a schedule's time as a time. The server writes it into the trigger text in 24-hour form
  - for Logs: every line in the time range, a start and end around a moment, filter counts, handler names, and Hassette's own warnings by default (#5264)
  - for Diagnostics: counters by time range (#5267); service failures, restarts and freezes (#5268)
  - for Config: where each setting was set, an app's defaults, and an edit Hassette hasn't read (#5271); a rejected edit (#2638); which changes need a restart (#4524)
  - for Apps and Jump to: searching recorded calls by device, with a count for each (#5274). Each app's runs and refused calls are served already (`design/specs/192-last-useful-run/design.md`)
