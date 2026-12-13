# Node-RED corpus survey

Docs repo: `node-red/node-red.github.io` at 2026-11-17 (Node-RED 5.0.10 release commit). Source repo: `node-red/node-red`, v5.0.10, HEAD 2026-12-11. All counts are from the shallow clones. Word counts are `wc -w` and include markup unless noted.

## 1. Published docs tree

- **Where:** `docs/` in the Jekyll site repo. Jekyll with kramdown (`_config.yml`: `markdown: kramdown`). It has 140 `.md` files (141 counting `docs/index.html`), about 72.4k words in total, plus generated HTML.
- **What is published:** every `.md` under `docs/` is published. Navigation is per-section hard-coded sidebars (`_includes/toc-*.html`, selected by each page's `toc:` frontmatter), not one global nav. No sidebar file lists every page, so orphan detection needs a link crawl. I did not do that.
- **Sections** (md files / words): `getting-started` 13 / 9.8k, `user-guide` 46 / 24.6k, `creating-nodes` 18 / 12.5k, `developing-flows` 4 / 3.4k, `faq` 6 / 2.4k, `tutorials` 3 / 1.4k, `telemetry` 1 / 0.7k, `developing` 1 / 0.07k, `api` 49 / 17.6k. Section index pages are included in these counts.
- **Not hand-written English user prose:**
  - `docs/api/modules/v/{0.20.0-beta.2, 0.20.0-beta.4, 0.20.0, 1.0, 1.3}/*.html`.
    - These are 137 generated JSDoc HTML files, 3.4 MB. They come from `node-red/jsdoc.json`, which has `_include: packages/node_modules/@node-red/runtime/lib/api` (2,542 non-blank JS lines) and the `jsdoc-nr-template` template.
    - They are versioned copies (five versions) and carry the same site chrome and module nav on every page.
    - The latest, v1.3, is 22 HTML files and about 10.3k words after stripping tags, script and style. That is an upper bound, because each page repeats the nav.
    - Exclude all of `docs/api/modules/v/**`. Keep `docs/api/modules/index.md`, which is a 3-line version list.
  - `docs/api/**` outside `modules/` (48 hand-written md files, about 17.5k words) is the Admin HTTP API, Storage, Context, Hooks, Library and Editor UI widget API. It is hand-written reference, not generated. Admin HTTP methods are one page per endpoint: about 5.1k words across about 25 pages. Editor UI widgets are about 7.6k words.
  - Redirect stubs: some pages have `redirect_from:` frontmatter. These are not separate files.
- **Out of scope, outside `docs/`:** `_posts/` (53 blog posts, 2013 to 2026, about 56k words), `blog/`, `about/` (11 md, about 8.4k words: community, governance, conduct, releases), `users/` (case-study images plus `_data/users.yml`), `index.html`, `feed.xml`. Excluding `about/` is a judgment call. It is governance and marketing, not docs.
- **Not in the docs repo:**
  - Core-node help text, the reference for each node, lives in the source repo at `packages/node_modules/@node-red/nodes/locales/en-US/**/*.html`. That is 36 files and about 13.3k words with markup. It is hand-written prose shown in the editor's Help sidebar.
  - The cookbook (cookbook.nodered.org) and the flow library (flows.nodered.org) are separate sites.
  - Neither is in the docs tree. Decide whether to include the node help (my suggestion: report it as a separate "in-editor help" bucket).
- **Versioned copies and translations:** none for the prose docs. The only versioned content is the generated API HTML. Translations exist only in the source repo's locale JSON and help HTML (nine non-English locales), not in the docs site.
- **Changelog:** not in `docs/`. The release notes are blog posts in `_posts/`, and `CHANGELOG.md` is in the source repo.

## 2. Markup inventory

Kramdown Markdown with Liquid, written in a Jekyll site. Headings start at `###`, because the layout renders `page.title` as `<h1>`. A heading count across the hand-written md files: `#` 11 (mostly inside code), `##` 2, `###` 418, `####` 258, `#####` 21.

| Construct | Syntax and a real example |
|---|---|
| Frontmatter | YAML between `---` lines: `layout: docs-getting-started`, `title: Running under Docker`, `toc: toc-user-guide.html`, `slug: docker`, optional `redirect_from:` list. Some `slug:` lists are YAML maps (`url`/`label`), as in `docs/user-guide/editor/workspace/nodes.md`. |
| Headings | ATX `###`/`####`. Some pages have an explicit id. |
| Admonitions | Only one kind: `doc-callout`, about 44 uses in 21 files. About 43 are `<div class="doc-callout">…</div>` blocks. There is one kramdown block IAL: `text…\n{:.doc-callout}` in `docs/user-guide/messages.md`. No Note/Warning variants. |
| Fenced code | ```` ```javascript ````, `json`, `html`, `markdown`, `yaml`, `sh`, `bash`, and bare ```` ``` ````. 478 fence lines, so about 239 blocks. |
| Liquid code blocks | `{% highlight javascript %} … {% endhighlight %}`: 72 `javascript`, 40 `json`, 2 `html`, 1 `shell`. |
| Indented code | 8-space indented blocks are used for shell commands and output (for example `docker run -it -p 1880:1880 …` in `getting-started/docker.md`). About 529 such lines across the docs. They need a strip rule, because they are not fenced. |
| Raw escape | `{% raw %}…{% endraw %}` (5 uses) wraps literal `{{payload}}` mustache. |
| Includes | `{% include … %}` appears in `getting-started/docker-custom.md`, `user-guide/concepts.md` and `user-guide/nodes.md` (grep match is broad, so confirm). Layouts pull in `_includes/*.html`, which are chrome and nav, not content. |
| Tabs | None as a directive. `{:.code-tab-md}` and `{:.code-tab-html}` are kramdown IALs on code blocks (5 uses each). |
| Tables | Markdown pipe tables are rare (1 file). HTML `<table>` is in 26 files (85 tags). Many API pages use `<dl><dt><dd>` (28 `dt`) for parameter lists. |
| Links | Inline `[text](/docs/user-guide/…)` (73 site-absolute), relative `../palette`, `#anchors`, external `https://github.com/…`. No reference-style definitions found. |
| Inline HTML | Heavy: `<div>` 280, `<code>` 215, `<a>` 178, `<img>` 143, `<p>` 104, `<span>` 78. Images are `<img>` inside `<div class="figure align-right">` with a style attribute. |
| Comments | `<!-- -->` in 1 file. |
| Templating | `{{ }}` appears only inside `{% raw %}` blocks or code (`{{payload}}`, `{{env.COLOUR}}`). Page templates are in `_layouts`/`_includes`, not in content. |

## 3. Page taxonomy

These are estimates, assigned by path. Node-RED has no Diátaxis structure, so some pages are mixed. Words are `wc -w` of the md files.

| Type | Pages | Words (est.) | Paths |
|---|---|---|---|
| Tutorial | 3 | 1.4k | `tutorials/*` (`first-flow` 589, `second-flow` 641, index 179) |
| How-to / recipe | about 14 | about 6k | `faq/*` (2.4k); `developing-flows/*` (3.4k, partly concept); `creating-nodes/first-node.md`, `creating-nodes/examples.md` |
| Concept / explanation | about 10 | about 6k | `user-guide/{concepts,messages,context,nodes,handling-errors}.md`, `developing-flows/{flow-structure,message-design}.md`, `telemetry/index.md` |
| Reference, hand-written | about 105 | about 38k | `api/**` outside `modules/` (about 17.5k); `user-guide/editor/**` (30 pages, 8.3k, UI reference); `creating-nodes/*` API pages (about 10k); `user-guide/{writing-functions,environment-variables}.md` |
| Operational | about 20 | about 18k | `getting-started/*` except index (9.5k); `user-guide/runtime/*` (6 pages, 5.6k); `user-guide/projects/index.md` (1.5k); `user-guide/node-red-admin.md` |
| Meta | about 8 | about 1.5k | `*/index.md`, `developing/index.md` |
| Generated reference | 137 HTML | about 10k+ (inflated by nav) | `api/modules/v/**`, excluded |

**10 largest pages** (md, words):

| Page | Type | Words |
|---|---|---|
| `user-guide/writing-functions.md` | reference / how-to | 2931 |
| `getting-started/docker.md` | operational | 2828 |
| `user-guide/runtime/securing-node-red.md` | operational | 2256 |
| `user-guide/runtime/configuration.md` | operational / reference | 1770 |
| `api/ui/editableList/index.md` | reference | 1561 |
| `getting-started/windows.md` | operational | 1551 |
| `creating-nodes/appearance.md` | reference | 1483 |
| `api/ui/typedInput/index.md` | reference | 1477 |
| `user-guide/projects/index.md` | operational | 1462 |
| `creating-nodes/help-style-guide.md` | how-to / style guide | 1457 |

**Reference prose:** it is hand-written. The only generated reference is the JSDoc HTML, which I propose to exclude.

## 4. Source size

The docs cover the Node-RED runtime, the editor, the node-authoring API and the core nodes. All of it is JavaScript, in a monorepo under `packages/node_modules/@node-red/`. Non-blank lines:

| Package | Lines | Notes |
|---|---|---|
| runtime (`lib/**/*.js`) | 13.7k | includes `lib/api`, which is the 2.5k JSDoc source |
| registry | 3.9k | |
| util | 9.3k | |
| editor-api | 3.5k | |
| `node-red` package | 1.3k | CLI and launcher |
| nodes (`.js`) | 12.1k | core node runtime code |
| nodes (`.html`, all locales) | 24.9k | editor templates plus help in every locale. English help only is 36 files, about 1.9k lines. |
| editor-client `src/js` | 60.2k | hand-written client code, 175 JS files in the package |
| editor-client `src/sass` | 11.9k | |
| editor-client `src/types` | 52.6k | **vendored** TS typings (`node/*.d.ts`) |
| editor-client `src/vendor` | 30.3k | **vendored** (ace, d3, jquery, jsonata, monaco, font-awesome) |

- **Suggested "documented source":** server side only. That is `@node-red/{runtime,registry,util,editor-api}` plus `node-red` and `nodes/core/**/*.js`. Include glob `packages/node_modules/@node-red/{runtime,registry,util,editor-api}/lib/**/*.js`, `packages/node_modules/node-red/**/*.js` and `nodes/core/**/*.js`. Exclude `**/node_modules/**`, `**/locales/**`, `**/test/**`.
- The non-blank total is about **43k lines**. The runtime, registry, util and editor-api `lib` JS comes to 30.3k, from `find … -path '*lib*'`. Adding nodes JS 12.1k and the `node-red` package 1.3k gives about 43.7k.
- **Editor client:** the hand-written editor is `editor-client/src/js` plus `src/sass`, about 72k lines. That is more than the whole server side, and the user-guide editor pages document it. Whether to count it is the decision for you. Two sensible variants are a server-only denominator (about 43k) and an all-hand-written denominator (about 115k).
- **Always exclude from the editor client:** `src/vendor/**`, `src/types/**` and `src/ace/**`. The `test/` tree is excluded too. There are no minified bundles committed in `src/`, because the build output is generated.

## 5. Authorship signals

- **No** `AGENTS.md`, `CLAUDE.md`, `.cursor` rules or `copilot-instructions.md` in either clone. `CONTRIBUTING.md` has no AI policy.
- **Docs repo** (`commits?path=docs`, 100 commits, 2022-08 to 2026-10-11): 3 commits carry AI trailers.
  - `2026-09-07` "docs: clarify nodesDir accepts an array of paths (#433)" has `Co-authored-by: Claude Sonnet 5`. The message is long and rationale-heavy.
  - Two `2025-05-09` "Apply suggestions from code review" commits have `Co-authored-by: Copilot`. These are GitHub review-suggestion commits, not a signal of AI-written prose.
  - There is one more AI-trailer commit in the whole site repo outside `docs/`.
  - 20 of the 100 commits are in 2026. Most 2026 commits are short, human-style messages ("Update raspberrypi.md").
- **Source repo:** the latest 100 commits (to 2026-11-13) show 3 with a `claude` match, all from a "claude/npm-11.21.2" branch (a dependency bump), not docs.
- **Prose style:** the docs are mostly human-written and older (2014 to 2020, with later patches). I did not run a style analysis. Treat the corpus as essentially human-authored with a few 2026 AI-assisted touch-ups.

## 6. Distortions

- **Generated API HTML (3.4 MB, five versions, repeated chrome and nav):** must be excluded, or it dominates the totals and duplicates itself across versions (cross-page repetition would be huge).
- **Admin API endpoint pages** are templated: near-identical headings and parameter tables across about 25 pages. This inflates the repetition metric. Report the API section separately.
- **Docs repo contains other content:** 53 blog posts (about 56k words, close to the size of the docs) and the 8.4k-word `about/` section. Scoping to `docs/` is essential.
- **Getting-started pages** are copy-pasted install steps per platform (docker, windows, aws, local, raspberrypi), so they repeat each other.
- **Code in prose:** `docker.md` and `writing-functions.md` are full of indented or fenced code and shell output, which inflates `wc -w`. `user-guide/runtime/configuration.md` has a long settings listing.
- **Heavy inline HTML** (`<div>`, `<table>`, `<img>`) inflates naive counts and sentence splitting. Strip tags before counting.
- **Reference lives partly elsewhere:** the node help (about 13k words) is in the source repo, so a docs-only count under-represents Node-RED's reference prose.
- **Dated content:** versioned 0.20 and 1.0 API pages, and the 2013 to 2026 span of blog posts.

## 7. Proposed normalization

**Include:** `docs/**/*.md`, so 140 files.

**Exclude (reason):**
- `docs/api/modules/v/**` (generated JSDoc HTML, versioned copies)
- `docs/**/*.html` (the same, plus `docs/index.html`, which is a landing page)
- `docs/**/images/**`, `*.png`, `*.svg` (binary or non-prose)
- `_posts/**`, `blog/**` (blog and release notes)
- `about/**` (governance and marketing, optional)
- `users/**`, `_data/**`, `_includes/**`, `_layouts/**` (site chrome)
- `docs/api/modules/index.md` (a 3-line version list)
- Optionally `docs/index.html`, which is not markdown anyway.

**Strip rules (apply in this order, on md text):**
1. Frontmatter: `^---\n.*?\n---\n` (DOTALL, at file start only).
2. Liquid code blocks (remove, do not keep contents): `{%\s*highlight[^%]*%}.*?{%\s*endhighlight\s*%}` (DOTALL).
3. Liquid raw wrapper (remove only the tags, keep the code if it is fenced): `{%\s*/?(end)?raw\s*%}`.
4. Other Liquid: `{%.*?%}` and `{{.*?}}` (after rule 3).
5. Fenced code: `^```.*?^```` (MULTILINE, DOTALL).
6. Indented code (8+ spaces, blank-line-bounded): `(?m)^ {8,}\S.*$`. Check that it does not eat list continuations (4-space lists exist), so require a preceding blank line.
7. HTML comments: `<!--.*?-->`.
8. Callouts: before stripping tags, count `class="doc-callout"` and `{:.doc-callout}` as admonitions. Then remove the wrapper tags and keep the text.
9. Kramdown IAL lines: `^\{:[^}]*\}\s*$` and inline `\{:[^}]*\}`.
10. HTML: drop `<(script|style|pre)\b.*?</\1>`, then `<[^>]+>`, keeping text content. Entities become spaces.
11. Links: `\[([^\]]+)\]\([^)]*\)` becomes `\1`. Images: `!\[[^\]]*\]\([^)]*\)` removed.
12. Inline code: keep the text (count as words), or strip. Decide once for all corpora.
13. Tables: HTML tables become cell text. Report tabular words separately where practical.

**Section splitting:** headings are `^#{3,5}\s` (also `##` if present). The page `title:` frontmatter plays the `h1` role. Do not split on `#` lines inside code (hence strip code first).

**Page-type mapping (path patterns):**

| Pattern | Type |
|---|---|
| `docs/tutorials/*` | tutorial |
| `docs/faq/*` (non-index), `docs/developing-flows/*`, `docs/creating-nodes/{first-node,examples}.md` | how-to |
| `docs/user-guide/{concepts,messages,context,nodes,handling-errors}.md`, `docs/telemetry/*` | concept |
| `docs/api/**` (non-index), `docs/user-guide/editor/**`, `docs/user-guide/{writing-functions,environment-variables}.md`, rest of `docs/creating-nodes/*` | reference |
| `docs/getting-started/*`, `docs/user-guide/runtime/**`, `docs/user-guide/projects/*`, `docs/user-guide/node-red-admin.md` | operational |
| `**/index.md`, `docs/developing/*` | meta |

**Per-1k-lines source ratio:** use the server-side set from section 4 (about 43k non-blank lines) as the primary denominator. Report the editor-client-inclusive ratio (about 115k) as a variant.
