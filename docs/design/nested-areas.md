# Nested areas, many authors per area, 200-line limit

Status: implemented. Part 1 of 4 (next: agent action config in the `agents` bundle; the compressor agent and catalog
hooks; search).

## Why

One area with one 100-char common text and 500-char tag texts is far too little: real projects have much more
to say about each part of the code. Areas and tags alone do not split it finely enough. Areas become a tree, any
number of authors write into one area, and what an agent gets for one area and one tag may be up to 200 lines.

## Goals

- Areas nest without a depth limit, by dots: `server`, `server.net`, `server.net.relay`.
- An agent walks the tree down: `index.md` shows root areas; `prompt` for an area shows its texts and its child
  areas with their descriptions; the agent calls `prompt` again for the child it needs.
- Tags stay as they are: a text belongs to a pair (area path, tag), plus a common text of the path.
- Many authors (the project, each bundle, separate files of the project) write texts for the same path; `prompt`
  gathers them all.
- Limit: what an agent gets for one (path, tag) is at most 200 lines. More is a problem a human resolves.

## Non-goals

- The compressor agent, catalog hooks, model config, search: parts 2-4.
- The process for resolving an over-limit area: the user designs it later. Here it is only a stop.

## Decisions (user)

- Nested areas by dots, any depth; a root area query returns its text and the next level of children.
- Tags remain a second dimension (path x tag).
- Limit: 200 lines per (path, tag) as served by one `prompt`; above that the write is refused and needs a human.

## Decisions (mine, the user left the how to me)

### Names and dictionary

- An area name is a dot path; each segment matches `[A-Za-z0-9][A-Za-z0-9_-]*` (no dots inside a segment, no
  empty segment). `areas.txt` keeps one line per node with its full path and a description of at most 50 chars,
  as now. Tags do not nest (a dot in a tag name is an error).
- `area add a.b` needs `a` active. `area remove a` removes `a` and its whole subtree: every node is marked
  removed (`!a.b`), one `echo:dictionary-changed` event per node, deepest first, so the catalog drops each
  node's knowledge as today. `area describe` is per node.
- Tags do not nest: `tag add` refuses a dot. An existing dotted tag keeps working.
- Orphans (an active `a.b` with no active `a`, from a project made before nesting) are roots: `index.md` lists
  every active area whose parent is not active, so nothing becomes unreachable. `migrate` lists them.
- Rename is out of scope (remove + add as today).
- The core does this (`echo_lib/changes.py`, `project.Dictionary`): it is about the dictionary, not the catalog.
  `Dictionary` gets `children(path)` and `roots()`.

### What the agent sees

- `index.md` lists tags and root areas only. Its text says: `prompt` lists the child areas of every area asked;
  go deeper with `prompt --area <child path>` when a child fits the task.
- `prompt --area server.net --tag code` prints, for each asked area: the common text and the asked tags' texts
  of that exact path (from every author), then `children:` with `- \`server.net.relay\`: description` for every
  active direct child. Ancestor texts are not repeated: the agent read them on the way down. Area `*` works as
  now. An area with no children prints no `children:` line.
- Skills bound to an area apply to that exact path only (same reason).
- Hints and requests take full paths: `hint add --area server.net ...`, `request area server.net.relay "why"`;
  a request for `a.b.c` whose parent does not exist is allowed (the reviewer adds the parents).
- `stats` reports per path as now.

### Many authors

- Knowledge stays one file per author per area: a `.md` file under `_echo/knowledge/` whose first line is the
  area path. Any number of files may name the same area (the merge already concatenates them). File names are
  free; `new`/`set`/`unset` default to `knowledge/<path>.md` (`_all.md` for `*`), `--file NAME` picks another
  file of the project. Bundles deliver their own files as now; two bundles never deliver the same file.
- `set` replaces the text in its target file only; `unset` removes it from its target file only. Other files of
  the path, the project's or a bundle's, are not touched (today `set` strips the tag from every other file; that
  goes). `--file` may not name a file a bundle delivered: those belong to the bundle; to change one, the project
  writes its own file next to it. The journal's `old` is the target file's old text.
- Texts of one (path, tag) from several files are joined in file-name order, separated by a blank line.
- The bundle `Collision` conflict (bundle text in an area that already holds the project's text) goes away:
  the texts sit side by side. In its place: installing or upgrading a bundle whose texts push a (path, tag) over
  the limit is refused with the over-limit message. The check runs once, before anything changes, on the
  knowledge as it will be after the whole operation (every bundle of the closure or of the upgrade, old
  versions of upgraded files replaced). Refused means nothing changed; the human shortens the project's text,
  then upgrades. The core asks the catalog for this check (the catalog installed: its line rules; not
  installed: no knowledge to check).
- Removing a bundle, or an upgrade that drops one of its areas, does not remove an area that has active
  children the bundle did not declare: it is reported as a conflict (`--keep` leaves the area to the project,
  `--take` removes it with the subtree).
- `--area FROM=TO` mapping maps prefixes: `tests=qa.tests` sends `tests` to `qa.tests` and `tests.unit` to
  `qa.tests.unit`. A mapping for a longer FROM wins for its subtree. `*` is not a valid TO for an area with
  children. The parent of every mapped area must be active in the project or be another area of the same
  bundle (or its includes), else install fails before changing anything.
- `bundle validate`: a declared dotted area needs its parent declared by the bundle or its includes.

### Limits

- Served text of (path, tag) = the path's common text + that tag's text, from all files of the path, joined as
  `prompt` prints them, without the `#`/`## tag:` header lines. At most 200 non-blank lines. It is checked for
  every tag that has text in the path, and for the common text alone. Common and tag texts share the budget on
  purpose: that is what one agent reads.
- Area `*`: each tag's text of `*` is a (path, tag) of its own, same 200 lines; it does not count against the
  asked area.
- Every line at most 500 chars, so the line limit cannot be dodged with one long line. (500: existing texts,
  echo's own included, have single lines up to 466 chars; a 300 cap would break them.)
- The old char limits (common 100, tag 500) go. Description of an area or tag stays 50 chars.
- Over the limit: `set` / `new` / bundle install refuse with `area X, tag T: N lines > 200: needs the user's
  decision`; `validate` and the catalog's pre-commit check report the same, so a hand edit cannot slip through.
- Cyrillic stays forbidden in knowledge.
- `bundle validate` (`echo_lib/bundles.py`, `TAG_LIMIT`) switches to the same line rules.

### Update of existing projects

- No data moves. Every existing text fits (500 chars < 200 lines). Existing areas have no dots in practice; an
  existing area `a.b` without an active `a` is listed by `migrate` (`add area a "..." or rename`), the catalog
  keeps working.
- `index.md` changes (root areas only, new wording): the catalog regenerates it on `bundles-changed` after the
  upgrade. Catalog bundle stays version 1 (not released yet, it ships with this release); echo bump `minor`; migration: `bundle upgrade`.
- Skills `echo` and `echo-hints` updated: walk down by children; requests with full paths; the 200-line limit.

## Left to the builder

- Exact output wording of `prompt`, `index.md` and errors, within the shapes above.
- Where the line rules live (one function shared by the catalog and `bundle validate`).
- Test layout. Tests use the parallel runner `python -m tests`.
