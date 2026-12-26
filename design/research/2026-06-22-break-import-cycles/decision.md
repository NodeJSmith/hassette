---
date: 2026-12-26
status: Decided
issues: "#3231, parent #633"
---

# Decision: enforce the layer map in our own checker

`tools/check_module_boundaries.py` enforces the layer map (`LAYERS`) and bans import cycles between files. We don't use `import-linter`, `pytest-archon` or Tach. This closes `research.md`'s open questions about the tool and which edges count.

## Why not an existing tool

- **It wouldn't replace the script.** The script also bans private-attribute reach-through into `Hassette` and `model_copy(update=)` on served models. Neither is an import rule, so adopting an import checker would mean running two tools.
- **Most of the work was already done.** The script already resolved relative and dynamic imports and exempted `TYPE_CHECKING` blocks. The layer map is a table plus one comparison, and the standard library's `graphlib` finds the cycles.

The contracts have the same shape as `import-linter`'s `layers` (with `exhaustive`) and `acyclic_siblings`, so the map could move there if the script ever becomes a burden.

## What it enforces

- **A package imports only from layers below its own.** Packages on one layer are independent. This replaced nine one-edge rules, which left every edge nobody had thought of legal.
- **Every package and root module is placed.** A new one fails until someone decides where it goes.
- **Cycles are checked between files.** Packages can't form a cycle once they are layered, so the check covers the case the map can't see: files inside one package.
- **Runtime imports only, imports inside functions included.** A `TYPE_CHECKING` import creates no runtime dependency. An import inside a function does, and exempting it would let a lazy import hide a cycle.
- **No baseline and no exceptions.** The tree was clean when the check landed, after #2489 removed the last upward imports.

`core/` has its own entry in `LAYERS`, ordering its subpackages and every module that sits directly in it (#3965). Any other package can get one the same way.

## What it doesn't count

Importing `hassette.app.loader` also runs `hassette/app/__init__.py`. The checker doesn't treat that as an import of `hassette.app`, because every package whose `__init__` re-exports its own modules would then be a cycle.
