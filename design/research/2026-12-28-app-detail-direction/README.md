# App Detail direction

**Date:** 2026-12-28
**Status:** Structure approved for App Detail. Theme, colors, fonts and spacing are provisional and still need their own review. Not built. Other pages haven't been designed in this look yet.

`mockup.html` shows the approved structure, with made-up data. Open it in a browser. The rules it settled are in `design/context.md`, Target Direction. This file records what was tried and why, so a later session doesn't reopen it.

## What the page is for

People open App Detail for one of two reasons: something happened that shouldn't have, or something didn't happen that should have. The page has to answer that before it reports general health.

## What was chosen, and over what

| Question | Chosen | Rejected |
|---|---|---|
| Overall look | A large plain-language headline, mostly grey, color only for problems | Weekly history strips per trigger; a shared timeline chart (its meaning wasn't clear at a glance); progress meters in dense rows |
| Headline length | One short sentence, details in a smaller line under it | Everything in one long sentence, which ran to five lines in the complicated cases |
| What a line stands for | One handler or job method, because each one does work and can fail by itself | One sentence per app, which hid what each trigger does |
| Line layout | Name first, trigger in words under it | "When this, run that" as a sentence, which put the name in a different place on every line |
| What the headline reports | Failures, then refused calls | When the app last ran, which was usually a routine interval job |

## What real data changed

The page was tested against a running instance with 69 app instances.

- A handler registered once for "up" and once for "down" records a miss on one registration every time the other runs. Listing every miss buried the useful ones, so only near misses get a row.
- One app had over 1,700 interval runs in a day. Those are counted in one line, not listed.
- 35 of the 69 instances had one handler or job. The largest had eight.

## Still open

- **Theme, colors, fonts and spacing.** The approval was for the structure. Review these on their own before finalizing anything.
- **Gone quiet.** An app can report no failures while a handler that usually runs has stopped firing. The page shows the old date but doesn't point it out.
- **Names Hassette can't put into words.** Custom events and lambda conditions have nothing readable to show.
- **Headline wording** for each situation (never ran, stopped, cut off from Home Assistant) is settled in spirit, not word for word.
- **What the backend doesn't serve yet:** app and connection changes (#4084), refused calls counted on the run, conditions as a list instead of one joined sentence, and the entity's own history around a run.
