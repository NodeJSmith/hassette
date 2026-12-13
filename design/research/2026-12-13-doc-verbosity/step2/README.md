---
topic: "Are hassette's Claude-written docs more verbose than peers'? (step 2: deletion test)"
date: 2026-12-13
status: Draft
---

# Doc verbosity step 2: what a reader actually needs

**Bottom line:** hassette's long pages are long mostly because they answer more of what readers ask: 64% of
independently written reader questions, against 28% for the human-written controls. Halving a page loses little,
but that is equally true of the controls, so it says more about LLM editors and these question sets than about
hassette. The evidence for excess detail is narrower: a handful of large sections that no reader question needed,
and a few sections that repeat what another section on the same page already says. Those are listed below. They
call for targeted edits, not a rewrite of the docs.

## Method

Seven hassette pages, picked from step 1's longest sections and from the types where hassette is furthest from its
peers, plus two controls: Node-RED `user-guide/context.md` (the same reader job as hassette's store page) and FastAPI
`async.md`. Each page went through these steps, all done by fresh agents:

1. **Questions with known answers** (`QUESTION-BRIEF.md`, `q/`). About 12 per page, written from source code and
   real user material (GitHub issues and discussions, and how hautomate's apps use each feature). The writers never
   saw the docs, so the questions come from the reader's job, not from the page text. Answers cite code.
2. **Full answers.** A smaller model answers from the full page only, quoting the passages it relied on.
3. **Section removal.** For each section an answer quoted, rebuild the page without that section and re-ask only
   the questions that relied on it. If the answer survives, the same information is somewhere else on the page.
4. **50% budget.** A separate agent, which never saw the questions, cuts the page to about half its prose, choosing
   what readers need least. A fresh agent then answers every question from the cut page.
5. **Blind grading** (`GRADING-BRIEF.md`). One judge per page grades every answer to a question (full page, cut page,
   each section-removed page) against the reference answer. Labels are shuffled and the judge never sees which
   version an answer came from.

The deterministic steps (resolving MkDocs snippet includes, building section-removed pages, building blinded sheets,
scoring) are in `../deletion_test.py`. Results per page are in `results/`, section plans in `plans/`, and the
slug-to-page mapping in `manifest.json`.

## Results

| Page | Prose words | Answered from full page | Cut kept | Answers lost by halving | Words in sections no question needed |
|---|---|---|---|---|---|
| store (concept) | 1,898 | 10 / 12 | 62% | 0 | 33% |
| database-telemetry (concept) | 3,691 | 6.5 / 12 | 59% | 2 | 54% |
| operating (operational) | 4,193 | 8 / 11 | 55% | 1 | 40% |
| web-ui (concept) | 1,338 | 8 / 12 | 63% | 0 | 15% |
| blocking-io-detection (concept) | 1,455 | 9 / 11 | 61% | 1 | 14% |
| bus methods (reference) | 2,566 | 9 / 13 | 47% | 0 | 58% |
| lifecycle (internals) | 2,641 | 3 / 12 | 50% | 0 | 30% |
| *Node-RED context (control)* | 661 | 3 / 11 | 56% | 0 | 12% |
| *FastAPI async (control)* | 3,293 | 3.5 / 12 | 52% | 1 | 87% |

Partial answers count as half. "Words in sections no question needed" is counted over the resolved page,
including code.

- **Coverage:** the hassette pages answered 53.5 of 83 questions (64%); the controls answered 6.5 of 23 (28%). The
  Node-RED page doesn't cover persistence settings, store options or function-node syntax. 87% of the FastAPI page sat
  in sections no question needed: it explains concurrency at length and says little about what users ask.
- **Halving:** the cut pages kept 47–63% of the prose and lost 4 answers across the seven hassette pages (2 of 53.5
  points). The controls lost 1 (0.5 points). An LLM editor told to halve a page keeps the facts it judges important,
  and on these question sets it mostly judges right, on both kinds of page.
- **Repetition within a page:** counting only questions the full page answered, removing a relied-on section left the
  answer intact in 34 of 87 cases on the hassette pages, against 7 of 13 for the controls. hassette's pages repeat
  themselves less than the controls do.
- **The internals page answers 3 of 12.** `core-concepts/internals/lifecycle.md` doesn't answer an app author's
  lifecycle questions (when hooks run, what an app sees when it fails or shuts down). It explains the machinery for
  someone working on hassette itself.

## Where the excess is

These sections either were never needed by any question, or could be removed with every answer that relied on them
surviving, because the page says it elsewhere. A section no question needed may still serve a reader job the question
set missed, so each needs a read before cutting.

- **`database-telemetry.md`:** "What Is Collected" (2,099 words including tables) was never needed. "Checking
  Telemetry Health" (379) is covered elsewhere on the page. Halving it lost the retention
  setting and when age-based retention runs, so those facts are buried.
- **`bus/methods.md`:** 58% of the page was never needed: "Idempotent registration" (468), "Confirm started, then
  wait for idle" (282), "Per-registration handler" (245), "`on_app_state_changed` and shorthands" (217). The
  `on_attribute_change` section (340) is covered elsewhere on the page.
- **`operating/index.md`:** never needed:
  "Limitations" (384), "Failures a retry can't fix" (277), "Sync-handler pool" (254), "Handler Exceptions" (226).
- **`internals/lifecycle.md`:** "Teardown Safety and Restart Refusal" (522) and "Resource Lifecycle & Supervision"
  (120) repeat the rest of the page. Separately, the page as a whole doesn't serve app authors (3 of 12).
- **`store/index.md`:** "How Reads Are Typed" (244) was never needed; both typed-read questions were answered from
  "What Can Be Stored". "Basic Usage" (145) is covered elsewhere on the page.
- **`web-ui/index.md`, `blocking-io-detection.md`:** little to cut (15% and 14% never needed). Halving the
  blocking-io page lost an answer, so it is near its floor.

## Limits

- One run per page: section removal and grading weren't repeated, so a single answer flipping is within noise. Treat
  page-level patterns as signal and single-section verdicts as leads.
- "Never needed" means no question in a ~12-question set needed it. The sets cover the main reader jobs (new user,
  operator, debugging, real issues) but not every job a page serves.
- Section dependence comes from the answering agent's verbatim quotes, so an answer that drew on two sections but
  quoted one can make a section look duplicated.
- Answering agents find information more reliably than people do, so "lost by halving" is a lower bound on what a
  human reader would miss.
- Three reference answers were wrong in the first run (blocking-io q1, bus methods q11 and q13) and were corrected
  against the code before those pages were regraded blind. Some others were flagged by their writers as less firmly verified (operating q9–q11, FastAPI q3–q5).
  Every version is graded against the same reference, so this affects absolute scores, not comparisons between
  versions.
