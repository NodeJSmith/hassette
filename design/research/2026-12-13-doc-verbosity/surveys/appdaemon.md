# AppDaemon docs survey

Corpus: `/tmp/claude-1000/s/532480790602/scratchpad/peers/appdaemon/repo` (HEAD "Bump version to 4.5.27", 2026-11-13). Sphinx + `sphinx_rtd_theme`, built on Read the Docs (`.readthedocs.yaml` -> `docs/conf.py`). Extensions: `sphinx_copybutton`, `autodoc`, `napoleon`, `intersphinx`, `myst_parser` (with `colon_fence`).

## 1. Published tree

`docs/` is the whole tree. `docs/index.rst` has one toctree (21 entries); every one of the 25 `.rst`/`.md` files is reachable from it. There are no orphans, no translations, no versioned copies, no blog. Non-text files are 45 PNGs, `css/tablefix.css` and `_templates/layout.html`. `docs/conf.py` is not content.

Files that are not hand-written user prose:
- `HISTORY.md` (12,366 words, 91 headings) is the changelog, one `## 4.5.x` section per release, each with `**Features**`/`**Fixes**` bullets.
- `AD_INDEX.rst` (801 words) is a hand-kept A-Z list of links, almost all markup.
- `DEV.rst` (2,372) and `TESTING.rst` (423) are contributor docs. `internals/*` (2,119 total) is dev notes with a "Subject to Change" warning.
- `COMMUNITY_TUTORIALS.rst` (133) is a link list, `index.rst` (335) is team credits and a toctree.
- Generated API reference comes from autodoc on Python docstrings (Google/napoleon style):
  - `AD_API_REFERENCE.rst`: 110 `.. automethod::` lines, pulling `ADAPI`/`Entity`/`ADBase` methods. AST count of those docstrings: **~14,400 words**.
  - `HASS_API_REFERENCE.rst:659`: `.. autoclass:: appdaemon.plugins.hass.hassapi::Hass` with `:members:`. 54 public documented methods, **~5,200 words**. Inherited ADAPI methods are not repeated.
  - `MQTT_API_REFERENCE.rst`: 5 `autofunction`s, ~1,000 words (estimate).
  - `internals/index.rst` (14 autoclass/automodule), `internals/scheduler.md`, `lifecycle.md`, `threading.md`: `:members:` on Scheduler, ADMain, Threading. Estimate 3-6k words, not measured.
  - Total generated is roughly 23-27k words, about a third as much again as the 72k words of source text. Docstrings are rendered in the published HTML but absent from the `.rst` files.

## 2. Markup inventory

Format: mostly reStructuredText (20 files), plus MyST Markdown (5: `ADDON.md`, `HISTORY.md`, `internals/{threading,scheduler,lifecycle}.md`). A stripper needs two parsers.

| Construct | RST syntax (example) | MyST syntax |
|---|---|---|
| Headings | Underline/overline chars: `Writing AppDaemon Apps` over `=====`; also `-----`, `~~~`, `^^^` (117 underlines in APPGUIDE) | `# Change Log`, `## 4.5.17` |
| Admonitions | `.. admonition:: Global Modules` + `:class: warning` + indented body (10 uses); also `.. note::` (1), `.. caution::` (1) | `:::{tip}` ... `:::` (7 fences), `:::{note}`, `:::{warning}` |
| Code blocks | `.. code:: python` (326), `.. code-block::` (65), body indented; also `::` literal blocks | ` ```zsh ` fences (15) |
| Includes | `.. literalinclude:: ../pyproject.toml` (TESTING, DEV) pulls code | ` ```{literalinclude} ../../appdaemon/__main__.py ` (4, code); ` ```{eval-rst} ` wrapping autoclass |
| Autodoc | `.. automethod:: appdaemon.entity.Entity.add`, `.. autoclass::`, `.. autofunction::`, `.. automodule::` | inside `eval-rst` |
| Tabs | none | none |
| Tables | `.. list-table:: Result Dict` with `:header-rows: 1`, `:widths:`, `* - **Key**` / `- cell` (9); no grid tables found | none |
| Frontmatter | none | none |
| Links | `` `text <url>`__ ``; `:meth:`, `:class:`, `:ref:`, `:code:`, `:func:`, `:doc:`, `:mod:` roles (about 75 in total); labels `.. _logs:` | `[text](url)` |
| Figures | `.. figure:: images/x.png` (51, with captions) | none |
| Inline HTML / templating | none in content; `_templates/layout.html` is Jinja but is not content. `|today|` substitution in `index.rst` | none |
| Comments | `.. TODO: ...`, commented-out blocks (APPGUIDE ~1705) | `<!-- -->` unchecked |

`.. code::` blocks carry the YAML/Python examples. Words inside them make up a big share of the `wc -w` counts, so strip them first.

## 3. Page taxonomy

All counts are `wc -w` on the raw source (markup and code included). Classification is mine, by title/content.

| Type | Pages | Words | Files |
|---|---|---|---|
| tutorial | 2 | 3,424 | `HASS_TUTORIAL`, `DOCKER_TUTORIAL` |
| how-to | 1 | 5,508 | `WIDGETDEV` (writing a dashboard widget) |
| concept | 5 | 20,813 | `APPGUIDE` (18,694; the main guide, mixes concept/how-to/API prose) and `internals/*` (4 pages, 2,119) |
| reference | 5 | 15,239 | `DASHBOARD_CREATION` (widget reference), `HASS_API_REFERENCE`, `AD_API_REFERENCE`, `MQTT_API_REFERENCE`, `REST_STREAM_API` |
| operational | 6 | 10,990 | `INSTALL`, `CONFIGURE`, `DASHBOARD_INSTALL`, `ADDON`, `UPGRADE_FROM_2.x`, `UPGRADE_FROM_3.x` |
| meta | 6 | 16,430 | `index`, `AD_INDEX`, `COMMUNITY_TUTORIALS`, `HISTORY` (changelog, 12,366), `DEV`, `TESTING` |
| Total | 25 | 72,404 | |

Ten largest: APPGUIDE 18,694 (concept); HISTORY 12,366 (meta/changelog); DASHBOARD_CREATION 10,081 (reference); CONFIGURE 6,338 (operational); WIDGETDEV 5,508 (how-to); HASS_API_REFERENCE 3,220 (reference); DEV 2,372 (meta/contributor); INSTALL 1,866 (operational); HASS_TUTORIAL 1,788 (tutorial); DOCKER_TUTORIAL 1,636 (tutorial).

Reference is a hybrid. The `*_API_REFERENCE` pages have hand-written intro prose around generated docstring text. `DASHBOARD_CREATION` and `CONFIGURE` are hand-written, and both are heavy with code and tables (38 figures in DASHBOARD_CREATION).

## 4. Source size

Documented code is Python, in `appdaemon/` (the package; tests live in `tests/`). Core docs target: `adapi.py`, `entity.py`, `adbase.py`, `plugins/hass/hassapi.py`, `plugins/mqtt/mqttapi.py`, plus the modules in the internals autodoc.

- Count `appdaemon/**/*.py`, excluding `appdaemon/assets/**`, `appdaemon/aui/**`, `appdaemon/widgets/**` (JS/CSS/HTML/YAML dashboard assets, no .py in them anyway) and `appdaemon/plugins/dummy/**`. Also exclude `tests/`, `conf/`, `scripts/` and `docs/conf.py`. There are no migrations or vendored deps.
- Non-blank lines: **~20,150** (all `appdaemon/**/*.py` is 20,290 across 82 files). `adapi.py` alone is 3,043 and `hassapi.py` is 1,548.
- Bundled front-end assets are 46 JS, 43 CSS and 27 HTML files in `appdaemon/assets`, plus widget YAML/JS/CSS/HTML in `appdaemon/widgets`. Exclude them. They are documented by `DASHBOARD_*`/`WIDGETDEV`, so decide whether the metric should count them (~words per 1k lines of Python only is simplest).

## 5. Authorship signals

- No `AGENTS.md`, `CLAUDE.md`, `.cursor*` or docs-related AI instructions. `grep -i claude|copilot` over `.github` and docs found nothing.
- `gh api commits?path=docs&per_page=100` (first page only): 100 commits, 2025-06-01 to 2026-11-13. **1** carries a `Co-Authored-By: Claude/Copilot/Cursor` trailer: 2026-10-18 "fix: refresh HASS services once Home Assistant has started" (a code fix touching docs, not a docs-authoring commit).
- Prose style: human, informal, occasional typos ("hostory" commit, "Note that" admonitions). No obvious LLM style found; I only skimmed. The internals notes (`docs/internals/*.md`) are newer and tidier. I haven't checked whether they are AI-assisted.

## 6. Distortions

- **Generated docstrings (~23-27k words) are not in the sources.** A source-only count undercounts reference. Decide to include or exclude consistently, and consider rendering via AST as I did (`doc-survey/ast_doc.py`).
- `HISTORY.md` is 17% of all words, and it is a changelog. Exclude it.
- `AD_INDEX.rst` is link-only. Exclude it.
- `APPGUIDE.rst` alone is 26% of words, and ~14.5k of its 18.7k words are outside `.. code::` blocks. It mixes concept, how-to and API text. A single page type will misrepresent it, so treat it as concept or split it by heading section.
- `DASHBOARD_CREATION.rst` is a widget catalogue: 38 figures, 55 code blocks, parameter tables. It is a list more than prose.
- `HASS_API_REFERENCE` `list-table` pages are cell fragments (`* - ``key``` / `- text`), so sentence splitting there is unreliable.
- Several pages are for contributors, not users (`DEV`, `TESTING`, `internals/*`, and `WIDGETDEV` arguably).
- `literalinclude` pulls code only (pyproject.toml lines 88-96/221, `__main__.py` slices), so it adds no prose.

## 7. Proposed normalization

Include: `docs/**/*.rst`, `docs/**/*.md`.

Exclude (reason):
- `docs/HISTORY.md` (changelog)
- `docs/AD_INDEX.rst` (link index)
- `docs/index.rst`, `docs/COMMUNITY_TUTORIALS.rst` (landing/link list)
- `docs/DEV.rst`, `docs/TESTING.rst`, `docs/internals/**` (contributor docs; keep as a separate "dev" bucket if wanted)
- `docs/conf.py`, `docs/_templates/**`, `docs/css/**`, `docs/images/**` (not content)

Strip rules (apply in order, on raw text):
1. Fenced MyST code: `^```[^\n]*\n.*?^```` (DOTALL, multiline). Treat ` ```{eval-rst} ` as code too, and note the autodoc inside it.
2. RST code and literal blocks: a line matching `^\s*\.\. (code|code-block|literalinclude|sourcecode)::.*$` plus every following line that is blank or indented deeper than that directive. Also `::` at end of paragraph, with its indented block.
3. Autodoc directives: `^\s*\.\. auto(method|class|function|module)::.*$` plus option lines (`^\s+:[a-z-]+:.*$`). If counting generated text, replace them with the AST docstring output.
4. Figures/images: `^\s*\.\. (figure|image)::.*` and their option lines. Keep the figure caption if wanted.
5. Admonitions: `.. admonition:: Title` and `.. note::`/`.. caution::` count one admonition each. Strip the `:class:` line and keep the body. MyST: `^:::\{(tip|note|warning)\}` and `^:::$`, same.
6. Comments and labels: `^\.\. (?!\w+::)(?!_).*` (`.. TODO`, commented-out blocks) plus their indented continuation. `^\.\. _[^:]+:$`.
7. Tables: `list-table` option lines `:header-rows:`, `:widths:`. Drop the `* -`/`  -` markers and keep the cell text. Flag the page as table-heavy.
8. Heading underlines: `^([=\-~^"'`#*+])\1{3,}\s*$` (RST). MyST headings `^#{1,6} `.
9. Roles and links: `:[a-z]+:`([^`]+)`` -> `\1`; `` `([^<`]+)<[^>]+>`__? `` -> `\1`; `\[([^\]]+)\]\([^)]+\)` -> `\1`. Replace `|today|` with nothing.
10. HTML/templating: none to handle in content.

Page-type mapping (path patterns):
- tutorial: `docs/*_TUTORIAL.rst`, `docs/HASS_TUTORIAL.rst` (but not `COMMUNITY_TUTORIALS`)
- how-to: `docs/WIDGETDEV.rst`
- concept: `docs/APPGUIDE.rst` (or split by heading)
- reference: `docs/*_API_REFERENCE.rst`, `docs/DASHBOARD_CREATION.rst`, `docs/REST_STREAM_API.rst`
- operational: `docs/{INSTALL,CONFIGURE,DASHBOARD_INSTALL,UPGRADE_FROM_*}.rst`, `docs/ADDON.md`
- meta/dev (excluded): `docs/{index,AD_INDEX,COMMUNITY_TUTORIALS,HISTORY,DEV,TESTING}.*`, `docs/internals/**`

Source globs: `appdaemon/**/*.py`, excluding `appdaemon/assets/**`, `appdaemon/aui/**`, `appdaemon/widgets/**`, `appdaemon/plugins/dummy/**` -> ~20,150 non-blank lines.
