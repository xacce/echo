# Catalog as a bundle; bundle areas set by the consumer

Status: implemented. Multi-descriptions for areas: separate design, input pending.

## Why

The catalog replaces CLAUDE.md: the agent reads `_echo/index.md`, picks tags and areas, calls `prompt`. Today all
of it is echo's core and cannot be left out. A project that wants echo's checks, triggers and bundles but keeps
working the usual way, through CLAUDE.md, has no choice. The catalog becomes the bundle `catalog`; without it
echo writes nothing into CLAUDE.md / AGENTS.md and agents work as everywhere else.

Bundles often bring their own areas (a tests bundle: area `tests`). The consumer decides which area of their
project receives that knowledge.

## Decisions

### What stays in the core

- Areas and tags with their descriptions: `areas.txt`, `tags.txt`, `area|tag add|remove|describe`, the check
  that every one has a description of at most 50 chars. The core knows them; it does nothing else with them.
- Install, versions and migrations, the bundle mechanism, triggers and checks, `run`, `history.jsonl`.
- Bundles still declare areas and tags; the core creates and removes them as bundle items.

### What goes to the `catalog` bundle

- Knowledge files, `set` / `unset` / `new`, `validate`, the base, `prompt`.
- `_echo/index.md` and the link to it in CLAUDE.md / AGENTS.md (private mode: CLAUDE.local.md).
- Hints and requests, `stats` / `hits.jsonl`.
- The rule that nested CLAUDE.md / AGENTS.md move into knowledge (`migrate`).
- The skill catalog: `_echo/skills/`, `skills.txt`, `skill add|remove|bind|unbind|list`.
- Claude skills `echo` and `echo-hints`.
- Its check: index up to date, links in place, no nested agent files, skills valid.

Not installed by default: `install --bundle catalog` or `bundle install catalog`.

### Dependencies

- A bundle that delivers knowledge or skills includes `catalog`: `pr`, `slots`, `tests`, `analysis-gate`,
  `mattpocock-skills`. `bundle validate` enforces it. Without the catalog their text has nowhere to go; a way
  to deliver it without the catalog (a managed block in CLAUDE.md, or two forms of the text) is for later.
- `core` keeps tags `code`, `feature` and a check that the echo migrations are applied. It does not include
  `catalog`.

### Commands

- The catalog's code moves out of `echo_lib/` into the bundle's files (`_echo/scripts/catalog/...`); the core
  does not import it. The commands are `python _echo/echo.py run catalog <command>`.
- `echo.py prompt`, `set`, `hint`, `request`, `stats`, `skill`, `index`, `migrate`, ... stay as aliases to
  `run catalog`, so existing CLAUDE.md lines, skills and habits keep working. Without the catalog an alias
  says: "install the catalog bundle".
- The core runs echo events the catalog binds to: `echo:dictionary-changed` (area/tag add, remove, describe)
  and `echo:bundles-changed` (after bundle install, upgrade, remove). The catalog rebuilds the base and
  `index.md` on them.

### Private mode

- The core keeps the mechanism: committed `_echo/`, `.gitattributes`, `info/exclude`, `echo.py local` on
  `git:post-checkout`.
- What lands outside `_echo/` is declared by bundles: a link line for the agent file and Claude skills. The
  core places them by mode: shared — CLAUDE.md / AGENTS.md and `.claude/skills/`; private — CLAUDE.local.md
  (with `@AGENTS.md` in an AGENTS.md-only repo) and `.claude/skills/` excluded per clone. Today only `catalog`
  declares them.
- Without the catalog private mode keeps `_echo/` and the hooks; there is nothing to hide from the team's
  agents.

### Bundle areas, chosen by the consumer

- Bundle knowledge may name an area, not only `*`. The area is declared in `areas` of `bundle.json`.
- The consumer maps it at install: `bundle install tests --area tests=qa`. The target is a new area, an
  existing project area, or `*`. No mapping: the area keeps the bundle's name.
- The mapping is stored in `_echo/bundles.json` with the bundle; upgrade and remove use it.
- A bundle never rewrites the description of an existing project area.
- Mapping onto an area where the project already has a common text, or a text of the same tag, is a conflict
  like on upgrade: nothing changes, the user reruns with `--keep` or `--take`. Multi-descriptions replace this
  later.
- Only areas are mapped; tags keep their names.

### Migration of existing projects

Every project installed before this version has the catalog built in. Install (not a step for the agent)
installs `catalog` on the update, with nothing lost:

- every file stays where it is: `knowledge/`, `hints/`, `hits.jsonl`, `history.jsonl`, `skills/`,
  `skills.txt`, `index.md`, the links;
- `bundles.json` records `catalog` as delivered with the current hashes, so no item is a conflict;
- installed `pr`, `slots`, `tests`, `analysis-gate`, `mattpocock-skills` are upgraded to versions that include
  `catalog`;
- `prompt` with the same tags and areas prints the same text before and after; the core and catalog checks
  pass.

Proof: tests run the update on a copy of this repo and on fixtures (shared, private, with hints and skills) and
compare `_echo/` and the `prompt` output before and after.

## Open

- Multi-descriptions for areas (several bundles and the project write into one area, the limit per writer).
- Delivering bundle knowledge without the catalog.
