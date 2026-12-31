---
paths:
  - "frontend/src/**"
  - "src/hassette/config/setting_ui.py"
  - "src/hassette/parts.py"
  - "src/hassette/pipeline_counters.py"
---

# Words in the Web UI

Text on a page is read at a glance by someone finding out what went wrong. Write the fewest plain words that answer them, then stop. These rules come from wording the maintainer rejected, so check new and changed text against them before showing it. `design/context.md` has each page's vocabulary.

- **Don't write about the page's subject as "it".** The heading already says what the page or row is about, so an empty list or a status is a short phrase with no full stop: "No handlers or scheduled jobs", not "It has no handlers or scheduled jobs."
- **Use the literal word for what happened.** Not a figure of speech or a softened version. "Called", not "asked for". "Did not pass filter", not "turned away". "`is_dark` was False", not "said no". "2 apps have problems", not "2 apps need a look".
- **Label with a plain noun.** "Trigger", not "What set it off". "Activity", not "What happened". A link says what it opens: "See details", not "See its counters".
- **Give the answer, not a pointer to it.** "INFO (from Log level)", not "Same as log level", which sends the reader to look it up.
- **Explain in one sentence.** If the reader needs a second one, the name or the design is probably wrong. Fix that first.
- **Leave out what doesn't help the reader.** No line that says a default is a default, that nothing is counted, or that something was skipped on purpose. Don't repeat what the heading, the section or the next row already says.
- **Use words a Hassette user knows, not ones from the code.** "Froze", not "stalled". "Run", not "execution". If a word needs explaining, pick another.
- **Say no more than Hassette recorded.** "Made no calls", not "did nothing".

When one of these is wrong for a case, or the maintainer rejects wording none of them covers, change the rule in the same PR.
