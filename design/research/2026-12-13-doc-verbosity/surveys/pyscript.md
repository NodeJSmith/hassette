# Corpus survey: pyscript (custom-components/pyscript)

Clone: `/tmp/claude-1000/s/532480790602/scratchpad/peers/pyscript/repo`, HEAD `5deb2f3` (2026-12-12), docs version 3.0.1. Counts are `wc -w` unless noted.

## 1. Published docs tree

- Sphinx, RST, `sphinx_rtd_theme` only (`docs/conf.py`: `extensions = ["sphinx_rtd_theme"]`). There is no autodoc, no mkdocstrings and no generated API reference. Built on Read the Docs (`.readthedocs.yaml`).
- The only nav is the single toctree in `docs/index.rst`: overview, installation, configuration, tutorial, reference, contributing, new_features, useful_links. Nine .rst files are published and none are orphans. `docs/` also holds conf.py, Makefile, make.bat and requirements.txt, which are not content.
- Not hand-written user prose:
  - `new_features.rst` (144 words) is a pointer page. It says the release notes live on GitHub and links to the stable, latest and 3.0.1 docs. It is not a changelog.
  - `contributing.rst` (75) and `useful_links.rst` (72) are community pages with only links and a few sentences.
  - `index.rst` (101) is a landing page: badges, a one-paragraph intro and the toctree.
  - Translations: none for the docs. `custom_components/pyscript/translations/*.json` are UI strings, not docs.
  - Versioned copies: none in the repo (RTD builds versions from tags).
  - Blog and changelog: none in the tree.
  - Outside `docs/`: `README.md` and `info.md` (HACS blurb) exist but are not published by Sphinx. `tests/README.md` is the dev guide.
- Generated content: none in the docs. `custom_components/pyscript/stubs/pyscript_builtins.py` is a signature stub for IDEs. `reference.rst` documents it in a short "IDE Helpers" section of 198 words and does not include it.

## 2. Markup inventory (reStructuredText)

| Construct | Syntax in this corpus | Count |
|---|---|---|
| Page title | `Reference` over `=========` | one per file (`index.rst` also has a `~~~~` underline for "Contents") |
| Section levels | `=` title, `-` section, `^` subsection, `~` sub-subsection. Underline only, no overline. | `reference.rst`: 10 `-`, 29 `^` (e.g. `@state_trigger` over `^^^^^^^^^^^^^^`), 6 `~`. `installation.rst` and `tutorial.rst`: 3 `-` each. `overview.rst`: 1 `-`. |
| Admonitions | `.. note::` followed by an indented body. Only one exists, at `tutorial.rst:64`. No warning/tip/versionadded. | 1 |
| Code blocks | `.. code:: yaml` or `.. code:: python`, blank line, then 3-space indented body. About 99 total. Also a literal block ending in `::` (about 4). | 99 code, 4 literal |
| Includes / snippets | None. The only `include` is a commented-out one at `reference.rst:4`: `..    include:: <mmlalias.txt>`. | 0 |
| Tabs | None | 0 |
| Tables | RST simple tables (`=== ===` borders), e.g. `reference.rst:501-510` and `:1647`. No grid tables. | 2 |
| Frontmatter | None | 0 |
| Links | External `` `text <url>`__ `` (anonymous). Internal anchors `` `this section <#task-unique-function>`__ `` and implicit section refs `` `Logbook and recorder`_ ``. Explicit targets `.. _State Variable Functions:` at `reference.rst:1547` and `:1813`. No `:ref:` or other roles. | about 100 internal |
| Inline markup | Literals use double backticks (about 890 per `grep`; this includes code spans inside code lines). Substitutions: `\|geq\|` is used in table cells at `reference.rst:506` but is never defined, because the include that would define it is commented out. Badge substitutions in `index.rst:26+` use `.. \|GitHub Release\| image::`. | |
| Inline HTML, templating | None. No jinja. | 0 |
| Comments | `..` followed by text, e.g. `reference.rst:4` | 1 |
| Toctree | `.. toctree::` with `:maxdepth: 3` | 1 |

## 3. Page taxonomy

Prose and code are split by a script that treats `.. code::` bodies as code (script outside the clone: `/tmp/claude-1000/s/532480790602/scratchpad/doc-survey/pys_stat.py`; section underlines are excluded from the word counts).

| File | Type | Prose words | Code words | Note |
|---|---|---|---|---|
| reference.rst | reference (hand-written) with embedded concepts and how-to | 19,844 | 1,414 | 21,543 `wc -w` |
| tutorial.rst | tutorial | 781 | 170 | 976 `wc -w` |
| overview.rst | concept | 561 | 0 | |
| installation.rst | operational | 181 | 28 | |
| configuration.rst | operational | 156 | 0 | the full config text is in `reference.rst` "Configuration" |
| new_features.rst | meta | 144 | 0 | |
| index.rst | meta | 99 | 0 | |
| contributing.rst | meta | 74 | 0 | |
| useful_links.rst | meta | 71 | 0 | |

| Type | Pages | Prose words |
|---|---|---|
| tutorial | 1 | 781 |
| how-to / recipe | 0 | 0 |
| concept | 1 | 561 |
| reference | 1 | 19,844 |
| operational | 2 | 337 |
| meta | 4 | 388 |

Only 9 pages exist, so a "10 largest" table is not possible. Order by size: reference, tutorial, overview, installation, configuration, new_features, index, contributing, useful_links.

`reference.rst` is about 83% of all words. It is a single page that works as the whole manual. Its top-level sections are:

| Section | Words (approx) |
|---|---|
| Function Trigger Decorators | 6,969 |
| Advanced Topics | 5,964 |
| Functions | 4,199 |
| Other Function Decorators | 1,359 |
| Configuration | 1,265 |
| State Variables | 791 |
| Reloading Scripts | 478 |
| Calling services | 239 |
| IDE Helpers | 198 |
| Firing events | 65 |

Treat reference sections as separate "pages" for per-heading stats. The reference content is hand-written prose, not generated. It is mixed with how-to, concept and operational material, and has no per-type split. A heading-based taxonomy inside `reference.rst` could map Configuration and Reloading Scripts to operational, and the rest to reference.

## 4. Source size

- Documented code: the Home Assistant custom component in Python. This is a Python-in-Python interpreter plus HA glue, so it is a dense, unusual source.
- Count `custom_components/pyscript/**/*.py`: 9,205 non-blank lines. The biggest files are `eval.py` (2,757), `jupyter_kernel.py` (839) and `__init__.py` (702).
- Suggested: exclude `custom_components/pyscript/stubs/` (stubs, 988 lines, plus a generator), which gives about 8,217 lines.
- Exclude `tests/` (18,966 non-blank lines, more than the component itself). Also exclude JSON and YAML files (`strings.json`, `translations/*.json`, `services.yaml`, `manifest.json`). There is no vendored code, no migrations and no frontend.

## 5. Authorship signals

- No `AGENTS.md`, `CLAUDE.md` or `.cursor` files. `.github/` has only `workflows/validate.yml`, and nothing in it mentions AI.
- GitHub API on `docs/` returned 100 commits, the cap, covering 2023-07-30 to 2026-12-12. Of these, 12 carry `Co-Authored-By: Claude/Copilot/Cursor` trailers. They fall between 2026-11-18 and 2026-12-10, so AI-assisted commits start in Nov 2026.
- Several of these AI-trailer commits are docs-only (for example "Docs: document the pyscript_running event ..."). The rest are code commits that touch `docs/`.
- In the 100 most recent repo commits, 39 carry AI trailers. This gives a rough picture of how much recent work is AI-assisted.
- Prose style: older text is the maintainer's own, informal, with long sentences. The newest additions (Nov-Dec 2026) are likely AI-assisted, and the maintainer's older text sits alongside them in the same page. I did not read the prose closely for style.
- Raw data: `/tmp/claude-1000/s/532480790602/scratchpad/doc-survey/pys_commits.tsv`.

## 6. Distortions

- One page is about 83% of the docs, so per-page averages are meaningless for this corpus. Report per-heading-section numbers instead.
- The corpus has only 9 pages, and 6 of them are under 600 words, so "words per page" will look very small. The statistic mixes a 20k-word manual with five stub pages.
- Admonitions: the corpus has one `.. note::`. Per-page admonition rates are near zero because the format is plain, not because the writing is terse.
- Fact: reference tables are RST simple tables with inline literals, so they are word-dense.
- Two undefined or commented-out items (`|geq|` and the `mmlalias` include) leave a few literal `|geq|` strings in table cells. This adds a couple of noise tokens.
- The "docs words per 1k source lines" ratio is high (about 2,400 prose words per 1k non-blank source lines) because the docs describe a language and its syntax, not an API. The source is also small, so that ratio is probably not comparable to a framework.
- The changelog is external (GitHub releases), so there is no changelog noise.
- `reference.rst` contains an unknown share of code examples inside prose paragraphs (about 1,414 words in `.. code::` blocks), which should be removed before measuring.

## 7. Proposed normalization

- Include: `docs/*.rst`. That is nine files, listed in `index.rst`.
- Exclude: `docs/conf.py`, `docs/Makefile`, `docs/make.bat`, `docs/requirements.txt` (build files, not content). `README.md`, `info.md` and `tests/README.md` are not published by Sphinx.
- Strip rules (apply in order):
  1. Code bodies: drop the line `^\.\. code::.*$` and every following line that is blank or starts with whitespace, up to the first non-indented non-blank line.
  2. Literal blocks: a paragraph ending in `::` is followed by an indented body. Drop the body the same way, and drop the trailing `::`.
  3. Comments: `^\.\.(\s.*)?$` lines that are not a directive (`^\.\. [a-z-]+::`) or target (`^\.\. _`), plus indented continuation lines.
  4. Targets and substitutions: `^\.\. _[^:]+:\s*$` and `^\.\. \|[^|]+\| .*$` (the badge `image::` lines and their indented `:target:` options).
  5. Heading underlines: `^([=\-~^])\1{3,}\s*$`. Keep the line above it as the heading text. Levels map to `=`=1, `-`=2, `^`=3, `~`=4 for `reference.rst`; `index.rst` uses `~` directly under the title, so derive level by order of first appearance per file.
  6. Admonitions: keep `.. note::` as a count (1), strip the directive line and keep the body as prose.
  7. Toctree: drop the directive and its indented entries (`index.rst`).
  8. Tables: drop border lines `^[=\s]{6,}$`. Keep the cell text (reference tables are short phrases), or drop it and count tables separately.
  9. Inline: ``` ``x`` ``` to `x`; `` `text <url>`__ `` to `text`; `` `Name`_ `` to `Name`; remove `|geq|` and other `|...|` substitutions.
- Taxonomy mapping by path:
  - `reference.rst` is reference (split by `-` headings; the Configuration and Reloading Scripts sections map to operational).
  - `tutorial.rst` is tutorial.
  - `overview.rst` is concept.
  - `installation.rst` and `configuration.rst` are operational.
  - `index.rst`, `contributing.rst`, `new_features.rst` and `useful_links.rst` are meta.
- Source: `custom_components/pyscript/**/*.py` excluding `stubs/`, counting non-blank lines, for about 8.2k lines (about 9.2k with stubs).
- Report authorship (12 of 100 recent docs commits with AI trailers, all from Nov-Dec 2026) as a note beside the metrics, not as a filter.
