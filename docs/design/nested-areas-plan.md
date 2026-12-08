# Nested areas Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** dot-path areas of any depth, many knowledge files per area, 200-line limit per (path, tag).

**Architecture:** the core (`echo_lib`) owns the area tree (parents, subtree removal, prefix mapping of bundle
areas, refusing bundle changes the catalog rejects); the catalog bundle (`catalog_lib`) owns line limits, the
children list in `prompt`, the root-only index and per-file `set`/`unset`.

**Tech Stack:** Python 3.10+ stdlib, unittest, `python -m tests`.

**Spec:** `docs/design/nested-areas.md`

## Global Constraints

- Segment: `[A-Za-z0-9][A-Za-z0-9_-]*`; area = segments joined by `.`; tags have no dot.
- 200 non-blank lines per served (path, tag) and per common text alone; 500 chars per line; description 50.
- Over-limit message contains `needs the user's decision`.
- Authors of one path joined in file-name order with one blank line between.
- Catalog bundle version 2; migration `migrations/unreleased/task-catalog-bundle.md` says `bundle upgrade`.

## Review Focus

- A legacy orphan `a.b` (no `a`): listed in `index.md` as a root, reported by `migrate`, `prompt` works.
- `set` on a path where a bundle file has the same tag: bundle file untouched, both texts served.
- Bundle install whose text overflows next to the project's text: refused, `_echo/` unchanged.
- `area remove a` with `a.b.c`: all three marked removed, every node's knowledge journaled and dropped.
- Mapping `tests=qa.tests` with bundle area `tests.unit` → `qa.tests.unit`; knowledge first lines and skill
  bindings follow.

---

### Task 1: Core area tree

**Files:** Modify `echo_lib/project.py` (Dictionary), `echo_lib/changes.py`, `echo_lib/errors.py`.
Test: `tests/test_changes.py`.

**Produces:** `Dictionary.children(path) -> list[str]` (active direct children, file order),
`Dictionary.roots() -> list[str]` (active areas whose parent is not active), `parent(path) -> str | None`
in `project.py`; `check_area_name(name)`; `changes.area_remove` removes the subtree deepest first, one
`area_marked_removed` event and one notify per node.

- [ ] Tests: `area add a.b` without `a` fails; `a.b..c`, `.a`, `a.` fail; `tag add x.y` fails; remove `a` with
  `a.b`, `a.b.c` → `!a.b.c`, `!a.b`, `!a`, events in that order; roots() includes orphan `x.y`.
- [ ] Implement, run `python -m tests tests.test_changes`, commit.

### Task 2: Catalog limits and per-file texts

**Files:** Create `bundles/catalog/files/scripts/catalog_lib/limits.py`; modify `knowledge.py` (`merged` joins
with blank line; `parse_text(text, path)`), `validate.py` (drop COMMON_LIMIT/TAG_LIMIT, use limits),
`changes.py` (`set_text`/`unset_text`/`new_file` take `file: str | None`; only the target file changes; a
bundle-delivered file is refused), `catalog.py` (`--file`). Test: `tests/test_catalog_nested.py`.

**Produces:** `limits.LINES = 200`, `limits.WIDTH = 500`, `limits.problems(merged_areas) -> list[str]`,
`limits.line_problems(where, lines) -> list[str]`.

- [ ] Tests: 201 served lines refused with `needs the user's decision`; common 150 + tag 60 refused; a 501-char
  line refused; `set --file other.md` beside `server.md` serves both; `set` leaves a bundle file's text; `unset`
  touches only its file; `--file` naming a bundle file is refused.
- [ ] Implement, run, commit.

### Task 3: Walking down: index and prompt

**Files:** `catalog_lib/index.py` (roots only, new head text), `base.py` (`children:` block), `migrate.py`
(orphans), `records.py` (request for a path with missing parents allowed). Test: `tests/test_catalog_nested.py`.

- [ ] Tests: index lists `server` not `server.net`; `prompt --area server --tag code` ends the area block with
  `children:` and `` - `server.net`: Net. ``; no children → no line; orphan in index and in `migrate`.
- [ ] Implement, run, commit.

### Task 4: Bundles

**Files:** `echo_lib/bundles.py`: prefix `map_area(name, amap)` used by `_content`/`_skill_line`/`desired`;
`check_mapping` (no `*` for an area with children); parent check before changes; `validate` (dotted declared
area needs declared parent; line rules from `catalog_lib.limits` per file); drop `Collision`; pre-flight
limit check over the whole install/upgrade via `catalog_lib.limits`; area removal with foreign children is a
conflict. Tests: `tests/test_catalog_bundle.py`, `tests/test_bundles.py`.

- [ ] Tests: the five Review Focus bundle cases; old collision test becomes "side by side".
- [ ] Implement, run, commit.

### Task 5: Ship

- [ ] Skills `echo`/`echo-hints` text (walk down, full paths, limit); README; catalog version 2; migration text;
  `python echo.py install .`, `bundle upgrade`; `python -m tests` green; whole-branch review agent; commit,
  `run pr open`.
