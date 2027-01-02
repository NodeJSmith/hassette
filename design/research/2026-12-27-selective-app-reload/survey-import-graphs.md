# Survey: how tools work out Python module dependencies

## Bottom line

- **No tool surveyed is sound.** All the static ones miss computed dynamic imports, and most miss literal `importlib.import_module("x")` by default. "Never silently misses" is only reachable with a static graph that over-approximates plus a **"restart everything" fallback** for what it cannot read. None of the surveyed tools pairs the two that way (they warn, ignore, or ask the user to declare).
- **Do not copy any one resolver.** Each has a hole that matters here: no parent `__init__` edges (ruff, grimp), either/or submodule-vs-attribute (ruff, grimp, testmon, gazelle), edges dropped silently on a syntax error (ruff, tach), a skipped `from . import x` (gazelle).
- **Runtime tracing is not the simpler option.** `sys.meta_path` and the `import` audit event see only the first import (observed). An `__import__` override misses `import_module` and misattributes PEP 810 lazy imports (observed on 3.15.3). hmr solves it by replacing the module class and executing module code itself.

### Recommended rule set (my synthesis; no single tool does all of it)

1. Parse every app-code file and walk the whole tree (`ast.walk`), `TYPE_CHECKING` blocks included.
2. Store **candidate names** per file, not resolved paths: every ancestor, the base of a `from`, and `base.name` for each imported name. Resolve candidates at change time against **old files plus new files**, under every root the file is importable from. This covers new, deleted, moved and shadowing files without a separate "unresolved" list.
3. Key nodes by resolved file path, and evict every `sys.modules` name that maps to it (the current `app_code_modules` already does this).
4. Fall back to restart-all when: a changed or app-code file does not parse; a file under the apps dir uses `import_module` / `__import__` / `pkgutil` / `runpy` / `spec_from_file_location` / `exec` in a form that is not a resolvable literal; or a non-`.py` change should trigger a reload at all. A literal `import_module("x.y")` is just another candidate.
5. Decide `import pkg` + `pkg.sub.attr` (hole H1 below) explicitly.

**Known holes that remain** (state them in docs): aliased or indirect dynamic import (`f = importlib.import_module`; a helper in an installed package that imports by string), string registries with no import edge, data files.

**H1, observed.** `second.py` does only `import pkg`, then `X = pkg.h.V` at import time, relying on someone else having imported `pkg.h`. Static analysis gives it no edge to `pkg/h.py`. After evicting only `h`, its captured value stays old (`captured 1 late 2`). Cheap over-approximation: when a submodule changes, treat its ancestor packages' *bare importers* (`import pkg...`, `from . import pkg`) as dependents too.

---

## Sources Found

Permalink base is `https://github.com/<repo>/blob/<sha>/`.

| Source | Type | Opened | Key takeaway | Relevance |
|---|---|---|---|---|
| [pants python dep parser](https://github.com/pantsbuild/pants/blob/2c90b36215b069eb46299e7ac817abadf29f83e0/src/rust/dep_inference/src/python/mod.rs), [rules.py](https://github.com/pantsbuild/pants/blob/2c90b36215b069eb46299e7ac817abadf29f83e0/src/python/pants/backend/python/dependency_inference/rules.py), [module_mapper.py](https://github.com/pantsbuild/pants/blob/2c90b36215b069eb46299e7ac817abadf29f83e0/src/python/pants/backend/python/dependency_inference/module_mapper.py), [subsystem.py](https://github.com/pantsbuild/pants/blob/2c90b36215b069eb46299e7ac817abadf29f83e0/src/python/pants/backend/python/dependency_inference/subsystem.py) | code | yes | tree-sitter; weak imports; ambiguity = no edge + warning; deleted-file handling; explicit `infer-dep` | Richest policy set |
| [ruff_graph collector](https://github.com/astral-sh/ruff/blob/1bc40e755464d5e39792f956cbdb7e1f42545281/crates/ruff_graph/src/collector.rs), [resolver](https://github.com/astral-sh/ruff/blob/1bc40e755464d5e39792f956cbdb7e1f42545281/crates/ruff_graph/src/resolver.rs), [analyze_graph.rs](https://github.com/astral-sh/ruff/blob/1bc40e755464d5e39792f956cbdb7e1f42545281/crates/ruff/src/commands/analyze_graph.rs) | code | yes | Submodule first, parent only as fallback; opt-in string imports; `include-dependencies` | Closest "file graph" |
| [ruff#13528](https://github.com/astral-sh/ruff/issues/13528) | issue | yes | `from models import User` resolved to `models/user.py` on a case-insensitive filesystem | Submodule-first pitfall |
| [grimp import_scanning.rs](https://github.com/seddonym/grimp/blob/058037822cd84a2a2ea0cd1fe611348263c30121/rust/src/import_scanning.rs), [import_parsing.rs](https://github.com/seddonym/grimp/blob/058037822cd84a2a2ea0cd1fe611348263c30121/rust/src/import_parsing.rs) | code | yes | One edge per name; mtime cache; parse error aborts the build | Resolver shape |
| [mypy build.py](https://github.com/python/mypy/blob/51606377bbb1ceb7f557b54dba9bf43fcab4fc4b/mypy/build.py), [server/update.py](https://github.com/python/mypy/blob/51606377bbb1ceb7f557b54dba9bf43fcab4fc4b/mypy/server/update.py), [dmypy_server.py](https://github.com/python/mypy/blob/51606377bbb1ceb7f557b54dba9bf43fcab4fc4b/mypy/dmypy_server.py) | code | yes (relevant parts) | `suppressed` (unresolved) deps are tracked; SCCs; blocker keeps old state | Best answer to Q3, Q6, Q7 |
| [pytest-testmon imports.py](https://github.com/tarpas/pytest-testmon/blob/415aa3dd74e3d1774fe0533922a62795d7e2342c/testmon/imports.py) | code | yes | Coverage tracing alone missed modules, so static import edges were added | Evidence against pure runtime tracing |
| [testmon docs](https://www.testmon.org/local/), [testmon#178](https://github.com/tarpas/pytest-testmon/issues/178) (open) | docs, issue | yes (search text) | Static files are not tracked; maintainer says declare them by hand | Q5 |
| [hmr core.py](https://github.com/promplate/pyth-on-line/blob/9ed0f4df5f7f64576b0121d575ee438582189254/packages/hmr/reactivity/hmr/core.py), [fs.py](https://github.com/promplate/pyth-on-line/blob/9ed0f4df5f7f64576b0121d575ee438582189254/packages/hmr/reactivity/hmr/fs.py), [primitives.py](https://github.com/promplate/pyth-on-line/blob/9ed0f4df5f7f64576b0121d575ee438582189254/packages/hmr/reactivity/primitives.py), [README](https://github.com/promplate/hmr/blob/dd3fbfb5f5e292f16faec0e721b91ac1b2100988/README.md) | code, docs | yes | Runtime tracking through a custom module class; `open` audit hook for data files; README warns on cycles and heavy `__init__.py` | Q4, Q5 |
| [CPython _bootstrap.py](https://github.com/python/cpython/blob/e62e59b2fa61dd492d67390afdc4ab8962f904c3/Lib/importlib/_bootstrap.py), [simple_stmts.rst](https://github.com/python/cpython/blob/e62e59b2fa61dd492d67390afdc4ab8962f904c3/Doc/reference/simple_stmts.rst), own probes | code, docs, probe | yes | Audit fires only on a cache miss; lazy import behaviour | Q4 |
| [CPython modulefinder.py](https://github.com/python/cpython/blob/e62e59b2fa61dd492d67390afdc4ab8962f904c3/Lib/modulefinder.py) | code | yes (parts) | Scans bytecode including nested code objects; keeps "bad modules" and "maybe missing" | Q1, Q7 |
| [PyInstaller modulegraph](https://github.com/pyinstaller/pyinstaller/blob/fc9324166217cead9dffd714ea73a5b8584ee8c7/PyInstaller/lib/modulegraph/modulegraph.py), [when-things-go-wrong](https://github.com/pyinstaller/pyinstaller/blob/fc9324166217cead9dffd714ea73a5b8584ee8c7/doc/when-things-go-wrong.rst) | code, docs | yes (parts) | Dynamic imports: "Analysis can detect nothing"; `--hidden-import` and hooks | Q2 |
| [gazelle file_parser.go](https://github.com/bazel-contrib/rules_python/blob/8c2ea5116ab702abf8769054fa7d89ff30191a15/gazelle/python/file_parser.go), [resolve.go](https://github.com/bazel-contrib/rules_python/blob/8c2ea5116ab702abf8769054fa7d89ff30191a15/gazelle/python/resolve.go), [annotations.md](https://github.com/bazel-contrib/rules_python/blob/8c2ea5116ab702abf8769054fa7d89ff30191a15/gazelle/docs/annotations.md) | code, docs | yes (parts) | Longest-prefix resolution; `include_dep` / `ignore` comments | Q1, Q2, Q7 |
| [tach dep_map](https://github.com/gauge-sh/tach/blob/7c27c8162f42e13cd961706abadab879be8e498a/src/dep_map/map.rs), [import.rs](https://github.com/gauge-sh/tach/blob/7c27c8162f42e13cd961706abadab879be8e498a/src/processors/import.rs), [faq.md](https://github.com/gauge-sh/tach/blob/7c27c8162f42e13cd961706abadab879be8e498a/docs/usage/faq.md) | code, docs | yes | Dynamic imports documented as unsupported; parse failure drops edges | Q2, Q7 |
| [django autoreload](https://github.com/django/django/blob/bb4be85f88aa6535bcebf2cf2f7ea5661d8b45b5/django/utils/autoreload.py), [werkzeug reloader](https://github.com/pallets/werkzeug/blob/48d43973bb934b4dd918a071f88c59deea84fdf0/src/werkzeug/_reloader.py) | code | yes (parts) | No graph: watch loaded files and restart the process | The "give up on edges" baseline |
| [streamlit local_sources_watcher.py](https://github.com/streamlit/streamlit/blob/8726ddc00515e26bd35f4aff904596747ac3f4be/lib/streamlit/watcher/local_sources_watcher.py) (L188) | code | yes | Unloads all watched modules because "determining all import paths ... is non-trivial" | Same baseline, in-process |
| [dagster asset versioning](https://github.com/dagster-io/dagster/blob/23a6e44cd7c661708ba69044b86fc8af59edff3a/docs/docs/guides/build/assets/asset-versioning-and-caching.md) | docs | yes | No code analysis: user-declared `code_version`, else treat as always changed | Q6 |

## Patterns Found

### P1. Static AST walk over the whole tree
- **Used by:** ruff, grimp, tach, Pants, gazelle, testmon.
- **How it works:** every `import`/`from` statement at any depth (functions, `try`, `if`) becomes a name, then resolves against source roots.
- **Strengths:** sees lazy and function-level imports and every importer, without running code.
- **Weaknesses:** blind to computed imports and to attribute-only access on a package (H1).
- **Example:** ruff `collector.rs` L45-135.
- **Read:** ruff collector.rs, grimp import_parsing.rs, pants mod.rs, tach import.rs, gazelle file_parser.go.

### P2. Unmeasurable import marked "weak", not dropped
- **Used by:** Pants.
- **How it works:** imports inside `try/except ImportError` or `with suppress(ImportError)`, and string imports, get `weak=True`. They still produce an edge when something owns the name. When nothing does, they are silent instead of warned.
- **Strengths:** optional dependencies do not spam warnings.
- **Weaknesses:** a misspelled or moved optional import is silent.
- **Example:** `mod.rs` L347-415, `rules.py` `_get_imports_info` L172.
- **Read:** both.

### P3. String-literal heuristic
- **Used by:** Pants, ruff (both opt-in), tach (`tach map` passes it unconditionally).
- **How it works:** any string literal that looks like a dotted path with at least 2 dots becomes a candidate. ruff and tach keep it only if it resolves.
- **Strengths:** catches Django-style settings strings and literal `import_module`.
- **Weaknesses:** the 2-dot default means `import_module("apps.helper")` (one dot) is **not** detected.
- **Example:** ruff `settings.rs` L61-64 (`enabled: false, min_dots: 2`); pants `parse_python_dependencies.py` L134-144; tach `import.rs` L217.
- **Read:** all three.

### P4. User-declared extra dependencies
- **Used by:** Pants (`# pants: infer-dep(...)`, `dependencies=`), ruff (`include-dependencies` globs), tach (`map.extra_dependencies`), gazelle (`# gazelle:include_dep`), PyInstaller (`--hidden-import`, hooks), Django/werkzeug (extra watched files).
- **Strengths:** trivial to build; the only answer anyone has for data files.
- **Weaknesses:** a missing declaration is silent, which is the failure hassette wants to avoid.
- **Read:** pants mod.rs L284, ruff analyze_graph.rs L136/L200, tach map.rs, gazelle annotations.md, PyInstaller doc L243-268, werkzeug `_find_stat_paths`.

### P5. Unresolved names kept as dependencies
- **Used by:** mypy (`suppressed`), modulefinder (`badmodules`, for reporting), Pants (narrow case: deleted files).
- **How it works:** mypy stores missing imports beside real ones. The daemon re-runs `find_module` on every suppressed name each update (`dmypy_server.py` L846), re-parses when a suppressed name now exists or a submodule dependency disappeared (`build.py` L4085, L4117), and when a submodule appears it marks `from pkg import name` users (`update.py` L1240). Pants injects a "deleted target" dependency when an unowned import matches a deleted file, so importers count as changed (`rules.py` L527-553).
- **Strengths:** adding or removing a file invalidates the right importers.
- **Weaknesses:** mypy's own comments show the corner cases (a name that could be a submodule or an attribute cannot be recorded until the file exists).
- **Read:** the lines cited.

### P6. Runtime tracking through a custom module object
- **Used by:** hmr.
- **How it works:** a `meta_path` finder loads in-scope files as `ReactiveModule`. Attribute reads made while another module is loading subscribe that loader to the name, so the second importer of a cached module is recorded. A `sys.addaudithook` on `open` tracks data files read during a tracked computation.
- **Strengths:** data files, dynamic imports and second importers, at name granularity.
- **Weaknesses:** replaces the module type and executes module code with a custom namespace. Tracking happens only while a computation is on the stack (`primitives.py` L32-41), so reads from a function called later are not edges (my inference from that code). README warns about cycles and heavy `__init__.py`. New files are not picked up by the finder probe (`path.is_file()`, not an `open`) (inference).
- **Read:** core.py, fs.py, primitives.py, README.

### P7. Runtime trace plus static backfill
- **Used by:** testmon.
- **How it works:** coverage records executed code; then the static imports of the executed files are added, resolved through `sys.modules`, because "a test that only reads a constant, a class attribute or a generated method of a module executes no line there".
- **Strengths:** shows that execution tracing alone under-reports.
- **Weaknesses:** coverage overhead; data files still invisible.
- **Read:** `testmon/imports.py` docstring and `ImportGraph`.

### P8. No graph: reload everything
- **Used by:** Django and werkzeug (process restart), Streamlit (unload all watched modules).
- **Strengths:** cannot under-approximate Python edges.
- **Weaknesses:** every change costs a full restart.
- **Read:** autoreload.py, _reloader.py, local_sources_watcher.py.
- **Note:** Django keeps `_error_files` so a file that failed to import is still watched (L30-33).

## Answers

### Q1. Resolution rules

| Tool | `import a.b.c` | `from pkg import name` | relative | `*` | parent `__init__` | conditional |
|---|---|---|---|---|---|---|
| ruff | `a.b.c` only (resolver.rs L37-49) | `pkg.name` if it resolves, **else** `pkg` (L51-82) | path components minus dots (collector.rs L55-70) | edge to `pkg` (L82) | **none** | all; `TYPE_CHECKING` on by default, switchable (L103) |
| grimp | exact module, else its direct parent (import_scanning.rs L292) | same function: `pkg.name` else `pkg` | L262; beyond top level dropped | `pkg.*` falls back to `pkg` | **none** | all; `TYPE_CHECKING` optionally excluded |
| mypy | module **and every ancestor** (build.py L1248-1260) | every name that is a submodule **and** `pkg` (L1262-1280) | `correct_rel_imp` L1220 | `pkg` | yes (also `add_ancestors` L3260) | skips statically unreachable |
| Pants | name; owner of it, else of its direct parent (module_mapper.py L164-190) | `pkg.name`, same fallback | rewritten to path (mod.rs L23-70) | base | importer's and each target's own ancestor `__init__.py`, **only if non-empty** (`content_only`) | all; `try/except ImportError` weak |
| tach | as written, resolved to `__init__.py` or `.py`, member fallback | `base.name` (import.rs) | resolved against file's module path | member fallback | no ancestor edges seen in `process_file` | `TYPE_CHECKING` skipped by default (faq.md L61) |
| gazelle | longest prefix (resolve.go L244-258) | same; **`from . import x` is skipped entirely** (file_parser.go L199) | handled in resolve.go L199- | name `*`, falls back by prefix | handled by Bazel target layout | records `TYPE_CHECKING` separately |
| testmon | via `sys.modules` | submodule if loaded, **else** `pkg`, then follows re-exports (imports.py L146-172) | `resolve_name` | follows star re-exports | only what re-export following reaches | all |
| modulefinder | each dotted part is loaded | tries the fromlist as submodules; "maybe missing" list (L547) | yes | copies global names | yes (packages are loaded) | all, including function bodies (L451) |

**Submodule or attribute.** Only mypy takes both. ruff, grimp, testmon and gazelle pick the submodule and fall back. Python does the reverse at runtime: it imports `pkg.name` only if `pkg` has no attribute `name` (`_bootstrap.py` L1413). For invalidation, take both.

**One file, two names.** mypy makes it a fatal error ("Source file found twice under different module names", build.py L4663). Pants reports ambiguity and infers **no** edge (module_mapper.py L515; explicit disambiguation or `by_source_root`). gazelle errors with "multiple targets" (resolve.go L350). ruff maps to file paths, so both names collapse to one node (lib.rs). testmon notes "A file can be imported under several names" and indexes all names to one path. Python itself creates two module objects, so hassette must key by path and evict every name.

### Q2. Dynamic imports

| Tool | literal `import_module` | literal `__import__` | variable / pkgutil | How the limit is documented |
|---|---|---|---|---|
| Pants | only with `string_imports` and ≥2 dots | yes (mod.rs L416) | ignored | declare `dependencies=` or `infer-dep` |
| ruff | only with `detect-string-imports` | same | ignored | `include-dependencies` |
| tach | string visitor, ≥2 dots, where enabled | same | ignored | FAQ: "dynamic imports ... are not supported" (L69) |
| grimp, mypy | no | no | ignored | no statement found in grimp's repo docs |
| gazelle | no | no | ignored (only `pytest_plugins` strings are read) | `include_dep` |
| PyInstaller | no | only via hooks/hidden imports | "Analysis can detect nothing. There will be no warnings" (doc L250-256) | `--debug=imports`, `--hidden-import`, hooks |
| hmr | caught at runtime | same | README claims support | n/a |

No surveyed tool falls back to "depends on everything". Dagster's analogue for unknown code is "changed every time" (P-source above, L53). Probe observed: `pkgutil.iter_modules` + `import_module(f"plug.{m.name}")` loads `plug.a` while the AST shows only `pkgutil`, `importlib`, `plug`.

### Q3. Not-yet-existing and shadowing files

| Tool | Behaviour |
|---|---|
| mypy | Tracks `suppressed`; re-resolves each update; handles add and remove (P5). `TODO: Namespace packages` in `find_added_suppressed` |
| Pants | Every run re-infers from the file set, so new files resolve naturally. Deleted files: P5. A new second owner becomes "ambiguous" and the edge is **removed** with a warning |
| ruff, grimp, tach | No memory of unresolved names; unresolved imports vanish. grimp's cache is keyed on file mtime and stores resolved edges (`caching.py` L102-143), so a newly added target does not refresh an unchanged importer's cached entry unless the cache name changes (inference, not verified: I did not read the cache-name construction) |
| tach `update_files` | Re-parses only changed files (map.rs L244-), so unchanged importers of a new file get no edge (inference from that code) |
| hmr | A `find_spec` miss leaves no subscription (inference) |

### Q4. Runtime alternatives

"Observed" = my probe: `a` imports `pkg.h`, then `b` imports it, then `b` runs function-level imports.

| Mechanism | First import | Second importer | Lazy/function import run later | Cost / breakage |
|---|---|---|---|---|
| `sys.meta_path` finder | yes | **no** (observed) | **no** when cached | cheap; importer identity not provided |
| `sys.addaudithook('import')` | yes | **no** (observed) | **no** when cached | Source agrees: audit is inside `if module is _NEEDS_LOADING` (`_bootstrap.py` L1327-1336). Cannot be removed (CPython `sys.addaudithook` has no removal API) [no source opened] |
| `builtins.__import__` override | yes | yes (observed) | yes for `import` statements, only when they execute | misses `importlib.import_module` (observed); explicit `__import__("x")` passes no globals, so importer unknown (observed); sees `('b','pkg',('h',))`, so submodule-vs-attribute still needs interpreting; process-global |
| `importlib.util.LazyLoader` | defers execution | records nothing about importers | n/a | not examined beyond that [no source found] |
| Scan module globals | after load | yes for bound objects | **no** | misses plain constants (`from h import X` gives an int with no origin) and unexecuted imports |
| Custom module class (hmr) | yes | yes | only inside tracked computations | see P6 |
| Coverage tracing (testmon) | yes | yes | only if executed | needs static backfill (P7) |
| **PEP 810 `lazy` (3.15)** | at first use | n/a | n/a | Observed on 3.15.3: the `lazy` statement triggers no `__import__("pkg")`; the global is a `lazy_import` proxy, not a module; on first access the override is called with the **accessor's** globals (`__main__`), not the declaring module `c`. So override-based edges are lost or misattributed. Docs: direct `globals()` access returns the proxy; `__import__`/`import_module` calls stay eager (simple_stmts.rst L920-933). Static AST sees `lazy from` as an ordinary import node (ruff `is_lazy`, grimp `is_lazy`) |

Answer: I found no sound runtime method that is also small. Static analysis sees function-level and lazy imports without running them.

### Q5. Non-code and no-edge dependencies

| Tool | Behaviour |
|---|---|
| Pants | opt-in `assets`: strings with a `/` that match a resource/file target (subsystem.py L85-105) |
| hmr | tracks files opened during module load via audit hook (fs.py L25-35). Probe: the `open` event fires even for a file that does not exist; `os.path.exists` raises none |
| testmon | not tracked, documented; open issue #178 |
| Django / werkzeug | only explicitly added extra files |
| mypy | "indirect dependencies" add edges found through types, not imports (build.py, docstring near L2736) |
| gazelle | manual; non-Python targets are an open feature request per annotations.md |
| All static | registration side effects through an imported module are covered by its import edge; a lookup by string with no import has no edge |

### Q6. Fingerprint vs dirty bit, and cycles

| Tool | Method | Cycles |
|---|---|---|
| mypy | Both: per-module interface hash compared with what each dependent recorded (`find_stale_sccs`, build.py L4749-4800), plus a transitive structure hash per SCC (L5424-5450) | Collapses into SCCs; any stale member restales the SCC; intra-SCC edges hash only the id |
| Pants | `--changed-dependents` walks reverse edges from changed files (vcs/changed.py L54-95) | file-level cycles tolerated (graph.py L748) |
| tach | reverse map + DFS with visited set (`get_closure`) | visited set |
| testmon | stores per-test checksums of depended blocks | visited set (`_closure`) |
| Dagster | user `code_version` hashed with input versions; no code analysis | n/a (asset DAG) |

For hassette: a **dirty bit** over a reverse closure with a visited set is enough and handles cycles for free. Transitive fingerprints need SCC condensation and pay off only when comparing across process restarts or skipping work when an interface is unchanged. Any byte change to a helper must restart importers, so there is no interface hash to exploit. `CodeGeneration.version_for` could be "number of the last swap that included a file in this app's closure", with no per-app hashing.

### Q7. Parse failure

| Tool | Behaviour |
|---|---|
| ruff | warns, file gets **no** imports (analyze_graph.rs L192) |
| tach | `if let Ok(...)`: edges **silently dropped** (map.rs L184, L260) |
| testmon | `parse_imports` returns empty (imports.py L49-54) |
| grimp | raises: the whole graph build fails (import_parsing.rs L47) |
| Pants | tree-sitter, error-tolerant; keeps what parsed (subsystem.py help) |
| gazelle | warns "BUILD target may be incorrect", continues with partial tree (file_parser.go L80-90) |
| PyInstaller | `InvalidSourceModule` node with no edges |
| modulefinder | SyntaxError recorded as a bad module (L381) |
| mypy daemon | "blocker": restores the old module state, remembers the module and the remaining changes, retries next update (update.py L272, L621) |

For hassette: keep the old graph and either refuse the swap or restart all. Never compute a narrowed set from a graph with a silently emptied node. The mypy shape (keep last good state, carry the changes forward) matches the syntax precheck already decided in the 2026-11-27 brief.

## Anti-Patterns

- Dropping a file's edges on parse failure (ruff, tach, testmon). Fine for a lint report; here it under-restarts.
- Removing an edge when a name becomes ambiguous (Pants). Invalidation should take all candidates.
- Either/or submodule-attribute resolution (ruff#13528 shows one way it goes wrong).
- Updating the graph only for changed files without re-resolving unchanged importers (tach `update_files`).
- Treating `sys.meta_path` or the import audit event as an edge recorder.

## Cost note

Own measurement: `ast.parse` + `ast.walk` over 300 files (2.5 MB, 2704 imports) took 344 ms on 3.14.8. Run it off the event loop and cache candidates per content hash, and only changed files are re-parsed. Resolution over cached candidate names is a set lookup.

## Gaps

- `sys.addaudithook` non-removability and `LazyLoader` behaviour: stated from background knowledge or not examined; not load-bearing.
- grimp's handling of dynamic imports: searched its README and docs for "dynamic", "importlib", "__import__", and ran one exa search; found no statement. The behaviour claim rests on the parser visiting only import statements.
- grimp cache staleness when a target is added (Q3): inference only.
- Bazel's own cycle and fingerprint behaviour: not opened, so left out.
