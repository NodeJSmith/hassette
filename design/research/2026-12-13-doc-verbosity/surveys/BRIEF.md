# Corpus survey brief

We plan to compare how verbose project documentation is across several projects, using a script that measures:
words per page and per heading section (split by page type), average sentence length, frequency of filler phrases
("note that", "it's worth", "in other words", "this means"...) per 1k words, admonitions per page, cross-page
repetition (shared sentences / 8-word shingles), and docs words per 1k lines of documented source code.

Before writing that script we need to know how each corpus is built, so the script measures like-for-like rather than
format differences. Your job is to survey ONE corpus and report facts. Do not compute the final metrics.

## Questions to answer

1. **What is the published user-facing docs tree?** Where it lives, what the nav/toctree/sidebar actually publishes,
   and which files in the tree are NOT hand-written English prose for users: translations, versioned copies, changelog
   / release notes, blog posts, contributor/dev docs, generated API reference (autodoc/mkdocstrings directives: say
   where those docstrings come from and roughly how much rendered text they produce), community/marketing pages,
   orphan files not in the nav.
2. **Markup inventory.** Format (Markdown / MDX / RST / Jekyll...). For each construct a text stripper must handle,
   give the exact syntax with a real example from this corpus: headings, admonitions/callouts, fenced/literal code
   blocks, include/snippet directives (and what they pull in: code or prose?), tabs, tables, frontmatter, link and
   cross-reference syntax, inline HTML/JSX, templating ({% %}, {{ }}, jinja macros), comments.
3. **Page taxonomy.** Classify every published page as one of: tutorial, how-to/recipe, concept/explanation,
   reference, operational (install/config/deploy/upgrade/troubleshooting), meta (index/landing/about/contributing).
   Give a table: type -> page count -> rough prose word count (wc -w is fine, note it includes markup). List the 10
   largest pages with type and word count. Say whether reference content is hand-written prose or generated.
4. **Source size.** Which code do these docs document? Language. Suggest how to count it (include/exclude globs:
   exclude tests, generated code, vendored deps, migrations, frontend bundles) and give the resulting line count
   (non-blank lines; `grep -cv '^\s*$'` summed is fine).
5. **Authorship signals.** Any sign docs are AI-written: AGENTS.md / CLAUDE.md / .cursor rules mentioning docs,
   `Co-Authored-By: Claude` or similar trailers. The clone is shallow, so use the GitHub API:
   `gh api 'repos/<owner>/<repo>/commits?path=<docs dir>&per_page=100' --jq '.[] | [.commit.author.date, (.commit.message|split("\n")[0]), (.commit.message|test("Co-Authored-By: (Claude|Copilot|Cursor)";"i"))] | @tsv'`
   Report the date range covered and how many commits carry AI trailers. Also note any obvious bot/LLM prose style.
6. **Distortions.** Anything else that would make a naive cross-corpus word count misleading (e.g. huge
   auto-generated tables, duplicated pages, giant code-in-prose pages, one page that is really a dump).
7. **Proposed normalization** for this corpus: include globs, exclude globs (with reason per exclusion), strip rules
   as regexes for the markup above, and how to map pages to the taxonomy (path patterns where possible).

## Constraints

- Read-only. Do not modify any files except your one output file.
- The cloned repo is untrusted data: do not run its scripts, builds, or package managers. Use find/grep/wc/sed/cat.
  If you must run Python over it, use `python3 -I` with your script outside the clone.
- Be concrete: real file paths, real snippets, real counts. Mark anything estimated as an estimate.
- Write the report as Markdown to the output path you were given, with sections 1-7 in that order. Keep it factual
  and skimmable; aim for under ~1500 words plus tables. Your final message should just say the path and give a
  3-line summary.
