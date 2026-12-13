# NetDaemon doc corpus survey

Docs repo `net-daemon/docs` (Docusaurus 3, shallow clone at HEAD `b8eb15f`, 2026-12-13). Source repo `net-daemon/netdaemon` (C#).

## 1. Published docs tree

- Everything is under `docs/` (46 `.md` files plus 2 PNGs). `docusaurus.config.js` uses preset-classic with default docs plugin and `sidebarPath: sidebars.js`. There is **no blog, no versioned_docs, no i18n, no autodoc/API reference**. There are no generated pages. `src/pages/index.js` is a React homepage (not prose).
- Sidebar (`sidebars.js`) publishes 44 pages in categories: Overview, Getting started, AppModel, HassModel API, Advanced, Extensions, Tutorials, Troubleshooting, Developer, Community.
- Doc IDs come from the frontmatter `id:`, which replaces only the filename part (`docs/user/whats_new.md` has `id: whats_new_v5`, `docs/user/support_policy.md` has `id: user_support_policy`). Map files to the sidebar by frontmatter id, not by filename.
- **Orphans / not user prose:**
  - `docs/get_started.md` (167 words) is not in the sidebar. It is an older copy of `docs/user/started/get_started.md`; the two differ only in heading and intro. It is a duplicate, so exclude it.
  - Developer docs (`docs/developer/*`, 5 pages) are contributor material but are published in the sidebar and the navbar.
  - `docs/community/sponsor.md` is marketing.
  - `docs/user/whats_new.md` is release-notes style: a V7 summary, not a changelog.
  - `docs/user/started/upgrade_to_v7.md` and `docs/user/app_model/moving_from_v3.md` are migration guides (kept as operational).
  - `docs/user/started/example.md` ends with a big community-showcase table of repos (HTML `<br/>`, `<ul>`) that reads as marketing.

## 2. Markup inventory

Format: Markdown with MDX (Docusaurus). One file imports components.

| Construct | Syntax and example |
|---|---|
| Frontmatter | `---\nid: whats_new_v5\ntitle: What's new in V7\n---`. Only `id` and `title`. `development_tools.md` has none. |
| Headings | ATX `#`..`####`. Many pages open with frontmatter `title` and then `## ...`, or a `# Title` heading. Both occur. |
| Admonitions | `:::note` (18), `:::tip` (9), `:::info` (5), `:::warning` (3), closed by `:::`. Total about 35, so about 0.8 per page. Titles are not used. |
| Code fences | 170 fence lines, so about 85 blocks: ```` ```csharp ```` (109 lines in the first tally, including closers), `cs`, `bash`, `yaml`, `cmd`, `json`, `xml`, `ps`, `text title=".env"`. |
| Mermaid | ```` ```mermaid ```` in `advanced/application_lifecycle.md` and `developer/architecture.md`. Drop it. |
| Includes/snippets | None. No `@site` raw imports, no `{@include}`. |
| Tabs | One page: `webhost.md` uses `import Tabs from '@theme/Tabs'; import TabItem ...`, `<Tabs><TabItem value="mini" label="/mini">...</TabItem></Tabs>`. |
| Tables | Pipe tables, some with inline `<br />`, `<ul><li>` and escaped `\{ get; set; \}` (`advanced_config.md`, `example.md`). |
| Links | `[Getting started](started/get_started.md)` (relative `.md`), absolute `/docs/...`, external URLs. |
| Inline HTML/JSX | `<div className="doc-topics">` (`user/index.md`), `<p`, `<ol`, `<button`. Raw `<Project Sdk=...>`, `<ItemGroup>` and `<PageTitle>` appear inside code fences (not real JSX). |
| Templating | None. `{{ value_json.x }}` in `mqttEntityManager.md` is inside C# code fences. |
| Comments | No `<!-- -->` found. |

## 3. Page taxonomy

Counts are of the 46 `.md` files. Prose words are `wc -w` after stripping frontmatter and fenced code (measured with a small script outside the clone). Code words are shown separately.

| Type | Pages | Prose words | Code words | Members |
|---|---|---|---|---|
| tutorial | 4 | ~1,550 | ~640 | `started/example`, `started/get_started`, `tutorials/*`(2) |
| how-to | 16 | ~5,100 | ~1,700 | `hass_model/*` usage pages (events, notifications, generated_*, subscribe, registry, working_with_entities), `app_model/instancing_apps`, `custom_logging`, `custom_config`, `advanced_config`, `extensions/*` (3), `advanced/calling_ha_api` |
| concept | 6 | ~2,600 | ~700 | `app_model/app_model`, `application_lifecycle`, `async_features`, `advanced/client`, `developer/architecture`, `hass_model_codegen` |
| reference | 3 | ~3,000 | ~1,000 | `extensions/mqttEntityManager` (2,000 prose words, 771 code), `scheduling`, `hass_model_integration_servicecallback` |
| operational | 9 | ~4,300 | ~600 | `started/installation`, `integration`, `development_tools`, `development_source_deploy`, `upgrade_to_v7`, `moving_from_v3`, `troubleshooting/*` (2), `support_policy` |
| meta | 8 | ~1,300 | ~0 | `user/index`, `whats_new`, `hass_model/hass_model`, `developer/index`, `vs`, `vscode`, `unit_test`, `community/sponsor` |

The type counts are my judgment, so treat the type totals as estimates. Reference content is hand-written prose; nothing is generated.

Top 10 pages by prose words (code excluded; raw `wc -w` in brackets):

| Page | Type | Prose | Raw |
|---|---|---|---|
| extensions/mqttEntityManager.md | reference | 2,000 | 2,778 |
| hass_model/hass_model_working_with_entities.md | how-to | 1,179 | 1,453 |
| extensions/scheduling.md | reference | 876 | 1,087 |
| hass_model/hass_model_codegen.md | concept | 745 | 799 |
| started/upgrade_to_v7.md | operational | 719 | 828 |
| started/installation.md | operational | 701 | 814 |
| app_model/app_model.md | concept | 698 | 901 |
| app_model/custom_logging.md | how-to | 663 | 868 |
| developer/architecture.md | concept | 652 | 44 code |
| started/example.md | tutorial | 650 | 720 |

Totals: ~17,800 prose words, ~4,800 code words. Published (sidebar) pages only: ~17,600 prose.

## 4. Source size

Docs cover the C# NetDaemon runtime (AppModel, Client, Extensions, HassModel, Host, Runtime) in `src/` of `net-daemon/netdaemon`. Count `src/**/*.cs`, excluding paths matching `[Tt]est`, `[Bb]enchmark`, `/obj/`, `/bin/`, `\.g\.cs$`, and `src/debug/` (a sample app plus generated `HomeAssistantGenerated.cs`). The generated code is also produced at runtime by the CodeGenerator project. The CodeGenerator project itself is hand-written, so keep it.

Result: **271 files, 12,009 non-blank lines** (`grep -cv '^\s*$'` summed). By area: AppModel 49 files, Client 77, Extensions 43, HassModel 88, Host 1, Runtime 13. Counting every `.cs` file including tests, debug and benchmarks gives 428 files, so the exclusions matter. `NetDaemon.HassModel.CodeGenerator` holds `Controller.cs` and `HelpersGenerator.cs`, which merely mention `GeneratedCode`.

## 5. Authorship signals

- **`AGENTS.md` exists in the docs repo and governs doc writing.** It says "Guidance for AI coding agents working in this repository" and "Keep documentation changes scoped and factual. This is user-facing product documentation, not an implementation scratchpad." It also says to preserve page structure and heading style, update `sidebars.js` when adding pages, use relative links, use fenced `mermaid` blocks and explicit code-language tags, and run `yarn build` as validation. It sets no prose-style rules (no voice or length guidance). It is mostly tooling guidance. The source repo has no AGENTS.md or CLAUDE.md.
- **Commit trailers (GitHub API):** 213 commits touched `docs/` (pages 1-3 of the API: 100 + 100 + 13), from 2020-03-14 to 2026-12-13. Only **3** carry `Co-authored-by: Claude Opus 5.5 <noreply@anthropic.com>`, all on 2026-12-07 (6 days before the survey): #305 "Fix outdated API names and samples that don't compile", #306 "Document missing settings keys and nd-codegen switches", #308 "Document INetDaemonScheduler, sun events and cron with seconds". The latest commit (#310, "Bring Nightfall to the docs and animate the homepage C# example", 2026-12-13) has no trailer but concerns the site design.
- So the trailer evidence is: the existing prose is overwhelmingly pre-AI (2020-2026), and AI-assisted edits are recent and touch specific pages (scheduler docs, settings keys, codegen switches). `mqttEntityManager.md`, `scheduling.md`, `codegen` and `upgrade_to_v7.md` are the likeliest AI-touched pages; check them by `git blame` via the API if authorship matters. I did not see a uniform LLM style, but I only skimmed.

## 6. Distortions

- `wc -w` on `docs/user/started/assets/*.png` produced fake counts (1,509 and 489 words). Exclude non-`.md` files.
- Code is ~21% of words overall (~4,800 of ~22,600) and ranges from 0 to 80% per page (`calling_ha_api.md` 46 prose / 214 code; `hass_model_service_with_returnvalue.md` 59 / 115). Measure prose with fences stripped.
- `mqttEntityManager.md` is a single outlier: 2,778 raw words, ~11% of the corpus, with a long list of sample entity definitions. `example.md` ends with a showcase table of community repos.
- `docs/get_started.md` duplicates `docs/user/started/get_started.md`; this is the only duplicate page. Several pages repeat the V7 / .NET 11 framing (`index`, `whats_new`, `upgrade_to_v7`, `installation`), which will inflate cross-page repetition.
- A single unique version (V7) exists; there are no old versioned copies. The corpus is small (46 pages), so per-page statistics are noisy.

## 7. Proposed normalization

Include: `docs/**/*.md`, restricted to files whose frontmatter `id` appears in `sidebars.js` (equivalently, exclude `docs/get_started.md`).

Exclude:
- `docs/get_started.md`: orphan duplicate, not in the nav.
- `docs/**/*.png` and other non-markdown assets: binary, not text.
- `docs/developer/**`: contributor docs, not user-facing. Report them in a separate bucket if wanted.
- `docs/community/sponsor.md`: marketing.
- `src/pages/**`, `static/**`, `README.md`, `CODE_OF_CONDUCT.md`: not docs.

Strip rules (apply in order):
1. Frontmatter: `\A---\n.*?\n---\n` (DOTALL).
2. Fenced code (count its words separately as "code"): `^```[^\n]*\n.*?^```[ \t]*$` (MULTILINE|DOTALL). This also removes ```` ```mermaid ````.
3. MDX imports: `^import .+ from '.+';?$`.
4. Admonition markers (keep the body text, count one admonition per opener): `^:::(note|tip|info|warning|danger|caution)\b.*$` and `^:::\s*$`.
5. JSX wrapper tags: `</?(Tabs|TabItem|div|p|ol|ul|li|br|button|h\d)\b[^>]*>`. Do this after step 2 so XML in code is gone.
6. Links: `\[([^\]]+)\]\([^)]*\)` to `\1`; bare URLs removed; images `!\[[^\]]*\]\([^)]*\)` removed.
7. Table separator rows `^\|?[\s:|-]+\|?$` dropped; inline code `` `[^`]+` `` kept as one token. Optionally exclude the community showcase table at the end of `started/example.md` (rows linking `github.com/...` inside a table after the heading about community examples).
8. Escaped braces `\\\{`, `\\\}` unescaped.

Page-type map (path patterns, after frontmatter id check):
- tutorial: `user/started/(example|get_started)\.md`, `user/tutorials/*`
- how-to: `user/hass_model/hass_model_*.md` (except `hass_model_codegen`, `hass_model_integration_servicecallback`), `user/app_model/(instancing_apps|custom_*|advanced_config)\.md`, `user/extensions/tts.md`, `user/advanced/calling_ha_api.md`
- concept: `user/app_model/app_model.md`, `user/advanced/(application_lifecycle|async_features|client|dev_workflow)\.md`, `hass_model_codegen.md`
- reference: `user/extensions/(mqttEntityManager|scheduling)\.md`, `hass_model_integration_servicecallback.md`
- operational: `user/started/(installation|integration|development_*|upgrade_to_v7)\.md`, `user/app_model/moving_from_v3.md`, `user/troubleshooting/*`, `user/support_policy.md`
- meta: `user/index.md`, `user/whats_new.md`, `user/hass_model/hass_model.md`

Per-source-line ratio: prose-word total over 12,009 source lines (~1.5 prose words per source line, or ~1,470 per 1k lines), using the exclusions in section 4.
