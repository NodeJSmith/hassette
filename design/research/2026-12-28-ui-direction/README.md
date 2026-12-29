# UI direction: Apps and App Detail

**Date:** 2026-12-28
**Status:** Structure and look approved for both pages, in light and dark. The Apps page's two switches and groups were added and approved on 2026-12-29. Not built. Other pages haven't been designed in this look yet.

`mockup.html` shows both pages with made-up data. Open it in a browser. The rules it settled are in `design/context.md`, Target Direction. This file records what was tried and why, so a later session doesn't reopen it.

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
| Order of the Apps list | What ran last, split by day, because people start from a time, not an app name. A switch gives A to Z, for when a fixed order helps | A to Z as the only order; names only in two columns, which was short but didn't say what an app did |
| Which run an Apps row describes | A switch: the last action (made a call or failed), or the most recent run | One run picked by a rule, which a reader would have to know about |
| Words for what a run did | "Called light.turn_off on Stair ceiling", and "Made no calls" | "Asked for"; "Sent"; the call with no verb; "Did nothing", which claims more than Hassette records |

## Look: what was chosen, and over what

| Question | Chosen | Rejected |
|---|---|---|
| Font | Schibsted Grotesk | Figtree, Source Sans, Atkinson Hyperlegible, Inter, Instrument Sans |
| Neutrals and accent | Cool greys, with blue for what's selected | Greys alone, which made the selected item easy to miss; neutral grey; warm grey; an all-grey tinted page |
| Where color goes | Tinted headline, icons by what starts a row, green for what worked, a filled main button | Color only for problems, which looked flat and muted; a deep blue sidebar |
| Depth | Raised panels on a pale blue page | Flat white with hairlines |
| Spacing | Medium | Roomy, which fit 4 app rows on the first desktop screen where medium fits 7; compact, which fit 10 but made the headline too small to stand out |
| Dark mode | Navy | Near black, where panels were hard to tell from the page; a softer slate, which looked muted |

## What real data changed

The pages were tested against a running instance with about 70 app instances.

- A handler registered once for "up" and once for "down" records a miss on one registration every time the other runs. Listing every miss buried the useful ones, so only near misses get a row.
- One app had over 1,700 interval runs in a day. Those are counted in one line, not listed.
- 35 of the 69 instances had one handler or job. The largest had eight.
- Apps that run on a short timer were always at the top of a newest-first list, so the first version moved them to their own group. The last-action view replaced that group: a timer run that makes no calls no longer counts. Timers that make calls all day still lead the list, which is accepted.
- An app's newest run is often not the useful one. A run that called Home Assistant says more than a later one that made no calls, and runs caused by Hassette starting rarely say anything. The last-action view covers both without a rule about what caused a run.
- 5 of 127 handlers had more than one kind of trigger. Their icon comes from the first one listed, since the text spells out all of them.

## Still open

- **Gone quiet.** An app can report no failures while a handler that usually runs has stopped firing. The page shows the old date but doesn't point it out.
- **Names Hassette can't put into words.** Custom events and lambda conditions have nothing readable to show.
- **Headline wording** for each situation (never ran, stopped, cut off from Home Assistant) is settled in spirit, not word for word.
- **"Pick a time"** isn't something the status bar's time range can do yet.
- **Button icons are inferred** from the entity's domain (`event`, `button`, `input_button`). Home Assistant also uses `event` for things like doorbells, so those get the button icon too.
- **What the backend doesn't serve yet:**
  - for App Detail: app and connection changes (#4084), refused calls counted on the run, conditions as a list instead of one joined sentence, and the entity's own history around a run
  - for Apps: nothing. Each app's runs and refused calls are designed in `design/specs/192-last-useful-run/design.md`
