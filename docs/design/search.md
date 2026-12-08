# Search: the catalog answers a word

Status: implemented. Part 4 of 4 of multi-descriptions (1: nested areas, done; 2-3: agent config, compressor and
catalog hooks, wait for the runner).

## Why

An agent reaches knowledge only through `index.md` -> area + tag -> `prompt`. If it picks the wrong area it never
sees the text it needs, and it cannot ask "what does the catalog know about deploy". Search lets it ask by one or
two words and get every related text from any area and tag, also texts that never use the word itself (`deploy`
finds a text about the release branch and version tags). The agent filters what it gets.

## Goals

- `python _echo/echo.py search WORD [WORD]`: one or two words; prints the related knowledge, best first.
- Relevance beyond the literal word: every knowledge text gets search keys written by a cheap model.
- Instant, offline, standard library only at query time; the model runs only when keys are made.
- Stats show what agents searched for, what found nothing, which texts search never finds.

## Non-goals

- Vector search (embeddings). Later, only if keys work badly.
- A model call per query.
- Searching hints, history, tasks, docs, code.
- Running key generation through the runner: the runner is not ready. Until then a catalog command runs it.

## Decisions (user)

- Keys come from a second prompt, next to the compressor: given a text, a model returns the strings to find it
  by, each one or two words (synonyms, related concepts, identifiers).
- A query is one or two words; both are normal use.
- Cheap models do it (haiku / opencode); later the runner runs it as a task.
- Stats: searches, what was found, what was not.

## Approaches

- A. Keys written by a model at write time + word matching at query time. Chosen: rides on the compressor work,
  instant and free per query, no dependencies. Weak spot: finds only what the model thought to write.
- B. A model picks sections for every query: best understanding, but seconds and money per query and nothing
  without an agent CLI. Possible fallback later when A finds nothing.
- C. Vector search: needs an external model or library; echo is standard library only. Later if A is not enough.

## Design

### What is searched

A section = one text of `knowledge.merged`, over all files of the area: an area's common text (area, common) or
a tag's text (area, tag), the tag section without the common text (else every tag of an area matches its common
words). Area `*` sections too. Only active areas and tags. Knowledge is English only (cyrillic is rejected), so
words are ASCII letters, digits and `_`.

### Keys

- Prompt: `bundles/catalog/files/scripts/prompts/keys.md`. Input after `---`: `area: A`, `tag: T` (or
  `common`), the area's and tag's descriptions, then the section text. Output between `<<<KEYS` and `KEYS>>>`:
  one key per line, 1-2 words each, lowercase English, 5-25 keys: words the text is about, synonyms, broader
  and narrower terms, identifiers and commands named in it. Nothing else.
- Stored in `_echo/search/keys.json` (committed): `{"AREA\tTAG": {"hash": H, "keys": [...]}}`, TAG empty for the
  common text, H = sha256 of the merged section text. A section whose text hash differs from H, or that has no
  entry, is stale.
- `python _echo/echo.py keys [--all] [--backend B --model M] [--parallel N]`: makes keys for stale sections
  (`--all`: every section) through the `agents` bundle (`agents.batch`), default claude / haiku, parallel 8;
  drops entries of sections that no longer exist; prints how many were made, failed, left stale. A failed job
  leaves its section stale. Jobs run in a fresh temp dir (the agent must not see the repo's CLAUDE.md, load
  knowledge or log hits), logs in that temp dir, `--check-clean` on the repo. A job fails on a nonzero exit, no
  markers or no valid key; keys are normalized (lowercase, a key of 3+ words dropped, duplicates dropped, first
  25 kept). `keys.json` is project data, not a generated file: it stays when the catalog is removed. Needs the `agents` bundle installed: otherwise it says so and does nothing.
- Keys are never edited by hand and never checked by the commit hook; stale keys are fine (see matching).

### Matching

- Normalize words: lowercase; split on anything but letters, digits, `_`; light stemming: drop a trailing
  `ing`, `ed`, `es`, `s` when 3+ letters remain. Applied to queries, keys, area and tag names, and text.
- Score of a section for a query of words q1 [q2]:
  - a key equal to the whole query: 10 (after normalizing both; word order ignored);
  - each query word equal to a word of some key: 4 (once per word; whole words, no substrings);
  - each query word in the area path or the tag name: 3;
  - each query word in the text: 1 per occurrence, at most 3 per word.
- Two words: every word must match somewhere (key, name or text); else score 0.
- Relevance cut, so search never returns everything that mentions a word:
  - a section needs a key or name hit (score >= 3): a word only somewhere in the text is not enough, unless
    nothing at all has a key or name hit, then text-only hits (score >= 2) are shown, marked `weak`;
  - a section below a third of the best score is dropped;
  - at most 25 sections in all (5 full + 20 listed).
- Then best first; ties: area order of `areas.txt`, then tag order.
- Thresholds are constants in `search.py`, tuned on real queries by the stats (queries with nothing found,
  sections never found).
- Stale or missing keys: the section is still matched by names and text, just without the key score.
- A key word that more than half of the sections (of 4 or more) have counts as a text hit, not a key hit: it
  tells nothing apart (the builder's call).

### Output

- Full sections, best first, prompt-style and grouped by area (`# area: A`, the common text if it matched,
  `## tag: T` + text), at most 5 and at most 200 non-blank lines in total: a section that does not fit whole is
  not cut, it goes to the list below.
- The rest: one line each, up to 20 more: `- A / T: <first 80 chars of the text>`, then
  "run `prompt --area A --tag T` for the rest".
- Nothing found: `nothing found for "<query>"; areas: ...` (the root areas with descriptions, as in index).

### Stats

- Each search appends to `_echo/hits.jsonl`: `{"time", "sha", "query": [words], "found": [[area, tag], ...]}`,
  `found` = every section with score > 0, tag null for a common text (`--no-count` skips it, like `prompt`).
  `stats` tells the records apart by `query` vs `served`; search hits are counted apart from `prompt` hits.
- `stats` adds: queries that found nothing (with counts), most frequent queries, sections never found by any
  search, how many sections have stale keys.

### Where agents learn it

- `index.md` (catalog HEAD text): "Don't know the area: `python _echo/echo.py search WORD [WORD]`".
- Skill `echo`: the same, plus: use the words of the task; two words narrow it.
- `search` and `keys` are catalog commands with core aliases, like `prompt`.

## Left to the builder

- Exact wording of `keys.md` (tested on haiku the way `compress.md` was: several passes, outputs judged).
- Code layout inside `catalog_lib` (a `search.py` module).
- Tests: matching and scoring on fixed keys; stale handling; output limits; stats; `keys` with a fake agent.
