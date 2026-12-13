---
topic: "Are hassette's Claude-written docs more verbose than peers'? (step 1: text heuristics)"
date: 2026-12-13
status: Draft
---

# Doc verbosity vs peers: text heuristics

**Bottom line:** hassette's prose is the tightest of the six corpora at the sentence level, but its pages and sections are
the longest. The words go into how much each page covers, not into padding inside sentences. Text heuristics can't
say whether that coverage is needed; that's the question for step 2 (the deletion test), aimed at the pages and
sections listed under "Where to aim step 2".

**Step 2 is done:** see `step2/README.md`. Long pages mostly buy coverage of what readers ask; the excess is a
handful of specific sections, listed there.

## Method

Six corpora: hassette and the peers from CLAUDE.md that publish docs (AppDaemon, pyscript, NetDaemon, Node-RED),
plus FastAPI as an outside benchmark for well-regarded docs. Peers are pinned to the SHAs in `corpora.toml` (current
HEAD on 2026-12-13, not pre-AI: pyscript has had AI-trailered docs commits since 2026-11-18, NetDaemon 3 on 2026-12-07;
the others are essentially human-written; 64% of hassette's docs commits carry a Claude trailer).

1. **Survey first** (`surveys/`): one agent per corpus, from a shared brief, recorded what is published, every markup
   construct, page types, the documented source, and authorship signals. The rules in `corpora.toml` come from these.
2. **Like-for-like rules:** only hand-written, published user docs. Changelogs, translations, blogs, orphan and
   contributor pages, link indexes and versioned copies are excluded. Generated API reference is never prose (all
   three corpora that have one: hassette, AppDaemon, FastAPI). Code, includes and tables are counted separately from
   prose; inline code is one token; admonition bodies and titles stay as prose. Each corpus gets an `internals` type.
3. **Trust check:** `measure.py` dumps the prose each page was reduced to. An independent agent compared raw and
   stripped text for at least five pages per corpus. It found Node-RED's edge-less pipe tables counted as prose (~8%
   of that corpus), plus smaller asymmetries (RST simple tables, `<code>` tags, HTML lists, admonition titles); all
   were fixed and the check rerun. Known remaining residue is under 1% per corpus (one Node-RED page renders a demo
   help panel as HTML, ~300 words).

Rerun: `uv run python design/research/2026-12-13-doc-verbosity/measure.py --peers-dir <dir> --out <dir>` (clones
peers at their pinned SHAs; writes `results.json` and the stripped text).

## Results

| | hassette | AppDaemon | pyscript | NetDaemon | Node-RED | FastAPI |
|---|---|---|---|---|---|---|
| Pages | 88 | 20 | 6 | 40 | 139 | 124 |
| Prose words | **104,463** | 39,617 | 20,689 | 14,309 | 47,500 | 86,202 |
| Prose words / 1k source lines | 1,683 | 1,966 | 2,518* | 1,192 | 1,086 | 4,054 |
| Median page (words) | **859** | 645 | 356 | 268 | 200 | 494 |
| Median section (words) | **76** | 44 | 284* | 59 | 46 | 60 |
| Sections over 300 words | **5.4%** | 4.4% | 46%* | 0.5% | 1.0% | 1.4% |
| Mean sentence (words) | **13.2** | 17.0 | 19.3 | 15.2 | 14.1 | 15.4 |
| Sentences over 30 words | 2.7% | 8.1% | 12.6% | 2.6% | 2.4% | 6.2% |
| Filler per 1k words† | **0.56** | 4.01 | 3.34 | 3.63 | 2.21 | 5.00 |
| Admonitions per 1k words | 1.31 | 0.45 | 0.05 | 2.38 | 0.93 | 4.56 |
| Prose shared with another page (8-word shingles) | 1.8% | 2.2% | 0.7% | 1.4% | 2.9% | 4.9% |

\* pyscript documents a Python dialect in one 19k-word page; its ratio and section numbers aren't comparable.
† `FILLER_PHRASES` in `measure.py`, minus `EXAMPLE_MARKERS` ("for example", "e.g.", "i.e.").

Median page words by type (pages in brackets):

| Type | hassette | AppDaemon | NetDaemon | Node-RED | FastAPI |
|---|---|---|---|---|---|
| tutorial | 821 (3) | 1,470 (2) | 358 (4) | 486 (2) | 546 (48) |
| how-to | 594 (23) | 3,642 (1) | 181 (14) | 587 (8) | 455 (45) |
| concept | 1,244 (26) | 13,565 (1) | 355 (6) | 803 (5) | 1,192 (6) |
| operational | **1,313** (16) | 748 (6) | 416 (9) | 366 (19) | 476 (13) |
| reference (hand-written) | **1,653** (12) | 701 (5) | 732 (3) | 142 (96) | — |
| internals | **2,641** (3) | 375 (4) | 360 (1) | — | — |

## What this says

- **Not sentence-level bloat.** hassette has the shortest sentences, a share of long sentences as low as the tersest
  peers, and a quarter to a ninth of the peers' filler rate. The voice rules (`.claude/rules/doc-rules.md`,
  `voice-guide.md`) appear to be doing their job. A sentence-trimming pass would recover little.
- **Not copy-paste repetition.** Cross-page shared prose is low (1.8%), and the hand-written reference pages share
  almost no verbatim wording with the docstrings the generated reference renders (0–1.7% of 8-word shingles per
  page). Paraphrased duplication isn't ruled out; that needs a semantic read.
- **Scope per page is where the size is.** hassette has the largest corpus in absolute terms and the longest pages
  and sections, especially operational (1.8–3.6x the peers' medians), hand-written reference (2.3–2.4x NetDaemon and
  AppDaemon) and internals (7x). Relative to its codebase it sits mid-pack, so the volume tracks a large surface; the
  open question is whether each page carries detail its reader needs.
- **Docstrings are bigger than the docs.** The documented source carries ~154k docstring words, against ~104k words
  of docs prose (AppDaemon: ~31k docstring words). The same tendency may live there; it's out of scope here.

## Where to aim step 2

Step 2 removes text and checks, with question sets that have known answers, whether readers still find what they
need. Aim it where the size is:

- **Largest sections:** `database-telemetry.md` "What Is Collected" (1,595 words) and "How Retention Works" (890);
  `operating/index.md` "Instances that need a restart", "What apps see during reconnection", "How shutdown is
  bounded" (~600 each); `web-ui/index.md` "Enabling and Accessing" (608); `blocking-io-detection.md` "Finding Blocking
  Calls" (585); the "Common Pitfalls"/"Common Errors" sections in `managing-helpers.md` and `cli/configuration.md`.
- **Types:** operational, hand-written reference and internals pages, where hassette is furthest from peers.
- **Control:** run one FastAPI concept page and one Node-RED operational page through the same deletion, so the
  compression agent's own tendency to cut can be subtracted.
