# FastAPI docs corpus survey

Clone: `/tmp/claude-1000/s/532480790602/scratchpad/peers/fastapi/repo` (HEAD "Release 0.168.0", 2026-12-11). Outside benchmark, not a peer. Counts below come from `wc -w`, grep, and a script at `/tmp/claude-1000/s/532480790602/scratchpad/fa_tools/survey.py`, which read the clone without executing it. Word counts include markup.

## 1. Published docs tree

- **Scope:** `docs/en/docs/` only. It has 159 `.md` files and 172,012 words, and `docs/en/mkdocs.yml` is the config (Zensical/Material, `mkdocstrings`).
- **Translations confirmed.** `docs/{de,es,fr,hi,ja,ko,pt,ru,tr,uk,zh,zh-hant}` each hold 129 md files, tracked in git, so there are 12 translated languages. Word counts range from 35k (ja) to 123k (hi), which is not meaningful because CJK has no spaces. Exclude all of them.
- **LLM translation tooling:** `scripts/translate.py` (489 lines) uses pydantic_ai (`Agent("openai-chat:gpt-6-astra")`) with `scripts/general-llm-prompt.md` (518 lines) plus a per-language `docs/<lang>/llm-prompt.md`.
  - `translate.py` only reads `docs/en/docs` and writes to `docs/<lang>/docs`. It skips `reference/`, `release-notes.md`, `fastapi-people.md`, `external-links.md`, `newsletter.md`, `management.md`, `contributing.md` and `translations.md`.
  - It does not rewrite English prose. Also: `translation_fixer.py`, `translation_git.py`, `doc_parsing_utils.py`, and the `.github/workflows/translate.yml` workflow.
  - `docs/en/docs/_llm-test.md` (495 lines) is English test content for that prompt tooling and is not in the nav. Exclude it.
- **Nav (`mkdocs.yml`):** 156 md files are listed. The 5 md files not in the nav:
  - `_llm-test.md`.
  - `agent-banner.md` and `translation-banner.md`. `scripts/docs.py` injects these into the staged build only (`docs.py:231,239`).
  - `environment-variables.md` and `virtual-environments.md`. They are real how-to/operational prose, included via macros or links from other pages (I did not verify exactly how).
  - The nav also lists `advanced/events.md` and `advanced/testing-events.md`, which are redirect-only entries with no file.
- **Non-prose content in the tree:**
  - **`release-notes.md`**: 59,627 words (34.7% of the tree), 8,045 lines, 354 `## x.y.z` version sections. Entries are one-line PR bullets like `* ✨ Add lifespan dependencies. PR [#16891](...) by [@tiangolo](...)`. It is a changelog, not prose.
  - **Generated reference (`reference/`):** 21 pages, 1,829 hand-written words. Each page is a short intro plus `::: fastapi.FastAPI` directives (61 directives in total).
    - The rendered text comes from `fastapi/` source: about 4.8k words in docstrings and about 29k words in `Annotated[..., Doc("...")]` strings, across all of `fastapi/`. Only a subset of members is rendered, so I estimate the rendered reference at roughly 20-30k words. This is an estimate, and the survey did not render it.
  - **Community and meta pages:** `fastapi-people.md`, `management.md`, `external-links.md`, `newsletter.md`, `help-fastapi.md`, `contributing.md`, `translations.md`, `project-generation.md`. These are templated from `docs/en/data/*.yml` (sponsors, people, contributors).
  - **`index.md`:** the sponsors block is script-regenerated between `<!-- sponsors -->` and `<!-- /sponsors -->`.
- No blog and no versioned copies in this tree. The docs are single-version, and `deployment/versions.md` is prose.

## 2. Markup inventory

Python-Markdown with extensions: `mdx_include`, `markdown_include_variants`, `pymdownx.blocks.admonition`, `pymdownx.blocks.details`, `pymdownx.blocks.tab`, `pymdownx.superfences` (mermaid), `attr_list`, `md_in_html`, `tables`, `footnotes`, `abbr`, and `zensical.extensions.macros` (Jinja).

| Construct | Syntax and example |
|---|---|
| Frontmatter | YAML, rare. `index.md` has `include_yaml: {sponsors: data/sponsors.yml}`. `release-notes.md` has `hide: [navigation]`. Regex `\A---\n.*?\n---\n`. |
| Headings | ATX with a custom anchor on every heading: `## Import Pydantic's `BaseModel` { #import-pydantics-basemodel }`. There are 1,146 `{ #id }` suffixes. Strip `\s*\{ #[^}]+\}`. |
| Admonitions | `/// tip` ... `///` (blocks syntax, not `!!!`). Counts: tip 188, note 175, warning 34, details 5, danger 5, so about 407 across 159 pages (about 2.6 per page). Optional title: `/// details | AI coding agents`. Closing `///` is on its own line. |
| Tabs | `//// tab | Python` ... `////`. There are 38 tab openers. Nested tabs use 4 slashes, so admonitions inside a tab use 3. |
| Fenced code | Triple-backtick with language (`python`, `bash`, `JSON`, `console`, `mermaid`; 12 mermaid blocks). Fences hold about 6,991 words (about 4% of the tree), of which release-notes has 1,210. |
| Include directive (main) | `{* ../../docs_src/body/tutorial001.py hl[2] *}`, 451 occurrences on 92 of 159 pages. Options are `hl[5:9]` (435), `ln[19:21]` (49, line-range selection), and `title[...]` (13). The path is relative to `docs/en/`, so it resolves to repo `docs_src/`. It pulls in **code only**, a whole file or an `ln[]` slice. |
| Include directive (legacy) | `{!> ../../docs_src/python_types/tutorial008b.py!}` and `{!../../docs_src/templates/templates/item.html!}`. Only 7 occurrences (python-types, templates, generate-clients), all code or HTML/CSS. |
| Inline code | Backticks. Many headings and list items contain code. |
| Tables | Pipe tables are essentially absent in docs/en/docs (0 lines starting with `|`). |
| Links | Relative md links with anchors: `[VS Code Extension](editor-support.md)`, `(../advanced/behind-a-proxy.md#enable-proxy-forwarded-headers)`, plus external URLs. |
| Inline HTML | `<abbr title="...">`, `<div>` (568, almost all in people/sponsor templates), `<span>`, `<img>`, `<br>`, `<style>`, `<details>`. Strip tags but keep `<abbr>` inner text. |
| Templating | Jinja `{% for user in members["members"] %}` and `{{ user.login }}` in `fastapi-people.md`, `management.md`, `index.md` (the `include_yaml` data). Skip these pages or strip `{%.*?%}` and `{{.*?}}`. |
| Comments | HTML `<!-- agent-banner -->`, `<!-- sponsors -->`. Strip `<!--.*?-->`. |
| Mkdocstrings | `::: fastapi.FastAPI` followed by an indented `options:` YAML block (reference/ only). Drop these lines, and decide separately whether to count the rendered docstrings. |
| Footnotes and other | `[^1]` footnotes exist. Keyboard keys, `==mark==` and `^^caret^^` extensions are enabled. |

**Included code per page:** I summed non-blank lines of every file named by a `{* *}` directive (whole file, ignoring `hl`/`ln`, so `ln[]` slices are over-counted).

| Type | Included code lines | Included code lines per page with includes |
|---|---|---|
| tutorial | 5,486 | |
| how-to | 4,314 | |
| meta | 45 | |
| concept | 59 | |
| all | 9,904 | median 52.5 |

Example: `tutorial/sql-databases.md` includes 1,103 lines of code on top of its 2,308 words (about 19 includes). Included code is not counted in `wc -w` at all, so it is invisible to a naive word count.

## 3. Page taxonomy

Classification used (path patterns): `tutorial/**` is tutorial. `advanced/**` and `how-to/**` are how-to. `deployment/**` plus `fastapi-cli`, `editor-support`, `ai-development`, `virtual-environments`, `environment-variables` are operational. `python-types`, `async`, `features`, `alternatives`, `history-design-future`, `benchmarks` are concept. `reference/**` (excluding `index`) is reference. `**/index.md` and all community pages are meta. Subjective call: `advanced/` is a feature guide that mixes how-to and concept, and I put it under how-to.

| Type | Pages | Words (wc -w, with markup) | Words excluding release-notes |
|---|---|---|---|
| tutorial | 48 | 43,900 | 43,900 |
| how-to (advanced + how-to) | 45 | 31,088 | 31,088 |
| operational | 13 | 13,781 | 13,781 |
| concept | 6 | 11,288 | 11,288 |
| reference (hand-written stubs) | 21 | 1,829 | 1,829 |
| meta | 26 | 70,126 | 10,499 |
| **total** | **159** | **172,012** | **112,385** |

Ten largest pages:

| Page | Type | Words |
|---|---|---|
| release-notes.md | meta | 59,627 |
| deployment/docker.md | operational | 4,237 |
| async.md | concept | 3,741 |
| alternatives.md | concept | 3,435 |
| deployment/concepts.md | operational | 3,104 |
| tutorial/bigger-applications.md | tutorial | 2,847 |
| index.md | meta | 2,694 |
| tutorial/query-params-str-validations.md | tutorial | 2,435 |
| tutorial/response-model.md | tutorial | 2,386 |
| tutorial/sql-databases.md | tutorial | 2,308 |

Median tutorial page is 642 prose words (fences excluded). **Reference content is generated** from docstrings and `Doc()` annotations; the `.md` files under `reference/` are stubs.

## 4. Source size

- **Documented code:** Python library `fastapi/` (framework, with Starlette and Pydantic underneath). It has 54 `.py` files and **21,266 non-blank lines** (`find fastapi -name '*.py' | xargs cat | grep -cv '^\s*$'`).
- The `fastapi/` tree also holds `.agents/skills/fastapi/**` (agent-skill markdown, about 4.1k words) and `py.typed`. Exclude both because they are not Python.
- Exclude `tests/`, `docs_src/` (493 `.py` files, 6,574 non-blank lines, which are doc examples and not documented code), `scripts/`, and `docs/*/` non-English trees.
- Comments and docstrings are counted in the 21k, and docstring/Doc() text is about 34k words, so `fastapi/` is more prose than a plain code count suggests. If the ratio is "docs words per 1k lines", consider reporting it with and without `Doc()` text in the numerator.
- There is no vendored, generated, or migration code in `fastapi/`. `fastapi/_compat` is hand-written.

## 5. Authorship signals

- **Instruction files:** no `AGENTS.md`, `CLAUDE.md` or `.cursor` rules at the repo root or `.github/` (searched to depth 3). The only agent artefact is the shipped skill at `fastapi/.agents/skills/fastapi/` (user-facing, documented in `docs/en/docs/ai-development.md`).
- **Commit trailers:** I pulled the last 100 commits touching `docs/en` via the API: 2026-11-09 to 2026-12-11, about one month. 0 carry `Co-Authored-By: Claude|Copilot|Cursor`. In 100 commits touching `docs/en/docs`, 13 have `Co-authored-by: pr-submit[bot]` and 1 has a human co-author. A bot, but not an LLM trailer.
  - Only 13 of the 100 commits in the `docs/en` pull are not release-notes or release-version commits, so the sample is thin for prose commits.
- **Prose style:** release-notes entries use emoji prefixes (✨ 📝 🔧) and are written by Sebastián Ramírez. Docs prose is conversational and has been stable for years, so it is human-written. The one clearly machine-generated text is translation output, which is out of scope.

## 6. Distortions

- `release-notes.md` alone is 34.7% of the words and would dominate any per-page or per-1k-line average. It has 354 version sections and 690 `###` subsection headings, which would also flood the per-heading statistics.
- It also inflates cross-page repetition shingles, because PR-bullet boilerplate repeats ("PR [#...] by [@tiangolo]").
- Included code (about 9,900 lines) is not in the md word count, so a "prose words per page" number is clean, but "page size" is understated for tutorial pages.
- Community pages (`fastapi-people`, `management`, `index` sponsor block, `external-links`) are template/table dumps with HTML and little prose.
- Reference pages are about 1.8k words of stubs but render about 20-30k words (estimate) of docstring prose, so counting them by file is misleading either way.
- Section anchors are on every heading (`{ #... }`), which adds a token per heading, and Material tabs repeat code across variants.
- Heavy `<abbr title>` use adds hover text that inline-HTML stripping would otherwise count.
- Cross-page repetition is expected from deliberate patterns: repeated `/// tip` and `/// note` boilerplate, repeated install snippets, and the `{* *}` include lines (the same file is shown several times with different `hl`).

## 7. Proposed normalization

**Include:** `docs/en/docs/**/*.md`.

**Exclude (with reason):**
- `release-notes.md`: changelog, not prose (report separately).
- `_llm-test.md`, `agent-banner.md`, `translation-banner.md`: translation tooling and build-injected banners.
- `reference/**` md: stubs for generated docs (report separately; optionally add rendered docstring text).
- `fastapi-people.md`, `management.md`, `external-links.md`, `newsletter.md`: templated or data dumps.
- `docs/{de,es,...}/**`: translations.
- `docs/en/data/**`, `overrides/**`, `css`, `js`, `img`: non-prose.

**Strip rules (apply in this order):**
- Frontmatter: `\A---\n.*?\n---\n` (DOTALL).
- HTML comments: `<!--.*?-->`.
- Jinja: `\{%.*?%\}` and `\{\{.*?\}\}`.
- Includes: `^\{\*\s+\S+.*?\*\}\s*$` (drop; record the count and, if wanted, the referenced file's non-blank lines separately). Also `^\{!>?\s+\S+!\}\s*$`.
- Fenced code: `^```.*?^```` (MULTILINE, DOTALL). Count words in fences separately.
- Mkdocstrings: `^::: .*$` followed by indented `options:` lines.
- Admonition and tab markers: delete the opener and closer lines `^/{3,4}\s*[a-z]+.*$` and `^/{3,4}\s*$`. Record the opener type and count (admonitions: `^///\s*(?!details)([a-z]+)`; details separately). Keep the body text.
- Heading anchors: `\s*\{ #[^}]+\}`.
- Links: `\[([^\]]+)\]\([^)]*\)` to `\1`; also bare URLs.
- Inline HTML: remove tags with `<[^>]+>` while keeping `<abbr>` inner text. Drop `<style>` blocks wholesale.
- Inline code: either drop it or keep it, decided consistently across corpora.

**Taxonomy mapping:** the path patterns in section 3 (`tutorial/` -> tutorial; `advanced/`, `how-to/` -> how-to; `deployment/` + the 5 named operational files -> operational; `python-types`, `async`, `features`, `alternatives`, `history-design-future`, `benchmarks` -> concept; `reference/` -> reference; everything else, including all `index.md`, -> meta).

**Source count:** `find fastapi -name '*.py' | xargs cat | grep -cv '^\s*$'` = 21,266.
