# Task: audit defensive checks that hide failures

Find every null / invalid-input / range / existence check that **should not exist in its current form**: it hides a failure, duplicates a guarantee already made elsewhere, or turns a bug into silence. Such checks make debugging and reading the code harder than the error they guard against.

Read-only. Do not change code. Do not read audit reports or files outside the repository, except your own output.

You classify and describe. You **never recommend**: no fixes, no proposed code, no advice wording ("should", "consider", "recommend", "suggest", "better to", "ought to") — the script rejects such records.

## Run parameters

The run message gives:

- `SCOPE` — paths of the code under audit (runtime/production code).
- `OWN` — the exact list of files you report on (one unit of SCOPE).
- `OUT` — absolute path of the output file.
- `NOTES` — optional project facts (what is generated, what is untrusted input, known conventions).

Report only checks **located in OWN**. Read anything in the repository (other modules, tests, apps) to find call sites, producers and readers.

Out of scope: tests, example/app code, build-time diagnostics. Read them only to confirm call sites.

## Problem kinds (closed list)

Every problem has exactly one kind from this list:

| Kind | Pattern |
|---|---|
| `SILENT-DROP` | input/message/object discarded (`continue`, `break`, skip) with no counter, log, error or throw |
| `SILENT-RETURN` | early `return` / `return false/null/None/default/nil` / empty result with no signal |
| `DEAD-CHECK` | check on a value that a generator, the type system or a module invariant already guarantees |
| `DUPLICATE` | the same input validated a second time on one path |
| `DEFAULT-VALUE` | a bad value silently replaced by a default (`x > 0 ? x : DEFAULT`, `x \|\| DEFAULT`, `?? default`) |
| `CLAMP` | a bad value silently clamped (`max(x, eps)`, `min(x, cap)`) |
| `SWALLOW` | exception/error caught and dropped (`catch {}`, `except: pass`, `_ = err`, `.ok()`, `unwrap_or_default`) |
| `IGNORED-RESULT` | an error/status/bool result discarded by the only production caller |
| `UNREAD-COUNTER` | a drop/error counter, stat or flag read only by tests or by nothing |
| `HANG` | a reader/parser contract that lets a normal consumer loop forever or read zeros/empty on malformed input |
| `AMBIGUOUS-FAILURE` | after a failure the caller cannot determine **which** situation occurred (see below) |

`AMBIGUOUS-FAILURE` — the "unknown situation". A function has several distinct failure causes, and on the production path they become indistinguishable. Two forms:

1. **At the source.** The function reports different causes with the same value — the same `false`, `null`, `-1`, empty collection, default struct, same error code or enum member.
2. **At the caller.** The function does report distinct values (`-1`, `-2`, `-3`, separate enum members, error types), but the production caller collapses them (`if (r < 0)`, `!= OK`, `catch (Exception)`, `if (!result)`) and handles all of them the same way.

```
int Parse(...) {                       // the return type does not matter
    if (<nothing to read>)  return -1; // normal: nothing to do
    if (<input malformed>)  return -1; // bad data from outside      <- form 1
    if (<state broken>)     return -2; // a bug
    ...
}
if (Parse(...) < 0) continue;          // -1 and -2 handled alike      <- form 2
```

It is a problem when the merged causes differ in meaning — normal absence vs. malformed input vs. a bug — and nothing else (log, counter, error detail, per-cause flag) tells them apart. It is **not** a problem when every merged cause means the same thing to the caller (e.g. "not found" reached by two lookups).

Where to report: form 1 — `line` = the function signature, `returns` = lines of all failing exits merged into one value. Form 2 — `line` = the caller's collapsing check, `returns` = lines of the distinct failing exits in the callee (may be in another file; give `"path:line"` strings then).

Anything you consider a real defect that fits **none** of these kinds is not a problem — record it as a `finding` (see Output). Never invent a kind.

## Value source — decides whether a check belongs

| Source | Check belongs? |
|---|---|
| `generated` code / build-time constant | no — guaranteed at build |
| `module invariant` (state the module itself set up) | no — duplicates a decision already made |
| `public API` caller (in-process) | yes, but loud (error/throw), never a silent return |
| `external input` (network, files, user, IPC) | yes, but with a signal (counter/log/error), never silent |
| `config` | yes, loud at load/startup |
| `reflection` / dynamic loading | yes, loud |

## Method (mandatory)

Do every sweep; do not stop after the obvious hits.

0. **Inventory.** Determine the language(s) in OWN. Build the grep pattern list for them covering: early exits, swallowed errors, clamps/min/max, ternary/coalescing defaults, ignored results, sentinel values (`-1`, `null`, empty), counters/stats/flags, functions returning bool/status/nullable. Grep OWN, keep the full list in your notes and give **every** line a verdict: problem / keep / normal logic. Do not write the output until the list is exhausted.
1. **File sweep.** Read every file in OWN fully. Any early exit / catch / clamp / default not in the inventory gets a verdict too. An unread file is a failure.
2. **Signal sweep.** For every returned status/bool/error, overflow-style flag, drop counter and stats field: find all readers. Only tests read it, or the only production caller discards it → problem.
3. **Duplicate sweep.** For every validation (parse, length, range, null, state), check whether the same value was already validated earlier on the same path (caller, earlier stage, generated code). The second check is a problem.
4. **Sentinel sweep.** For every value that is a sentinel when something is missing or unregistered (`-1` index, null handle, empty lookup), follow **every** use and report each place where the sentinel becomes a silent no-op or empty result.
5. **Lookup sweep.** For every lookup that can miss (map/dict get, find, exists, has-component, cache) followed by skip/return: is the miss normal (documented race, teardown) or a lost message? If a sibling path counts the same failure and this one does not → problem.
6. **Consumer sweep.** For each reader/accessor API in OWN, open its production consumers (including app code) and check what they get on malformed input (zeros, empty, stale).
7. **Ambiguity sweep.** For every function in OWN that can fail (any return type, out params, thrown errors): list every failing exit and its cause. Then for each production caller: which causes can it still tell apart? Causes of different meaning that end up indistinguishable — in the function or at the caller → `AMBIGUOUS-FAILURE`.

Per row:

1. Find **every** production call site. Trace where the value comes from.
2. State whether the failing branch is reachable today, and from what input.
3. Cannot confirm reachability or call sites → drop the row. No guesses.
4. Re-open the file at the cited line before writing the row; the check must literally be there.
5. One condition per row. Split an `if` whose conditions have different value sources.

## Grades

- **A** — a real failure becomes silence on a hot/production path: data lost, state frozen, process stalled, no trace anywhere.
- **B** — dead or duplicate check, or a silent branch that merges a bug with a normal state; misleads the reader about the data flow.
- **C** — silent clamp/default of external input or config; bounded cost, diagnostics lost.

Grade by what happens **today**. "Today" means whether production code executes the check, not how often the bad value arrives:

- the check sits on a path production code runs, and the bad value can come from outside (network, peer build, file, config, caller) → grade by impact (**A** if data/state is silently lost), even if the bad input is rare or not seen in normal play;
- no production code executes the check, or the bad value cannot be produced by any current code (generated / module invariant) → at most **B**, and `reachable` says so.

Not problems:

- loud error/throw at registration, startup or config load — the right place to fail, even if it re-checks generated values;
- raw-memory / buffer bounds whose failure is flagged and read;
- parsing of external input whose failure is counted or reported;
- idempotent dispose/close, teardown guards, documented races.

Config: a documented "0/empty = default" covers only that value. Any other invalid value silently mapped to a default is a problem.

## Output — strict, machine-read

`OUT` is a **JSON Lines** file read by a script. Every non-empty line is one JSON object. Nothing else in the file: no markdown, no prose, no code fences, no trailing commas. A record with a missing, extra or invalid field is rejected.

Record types and their exact fields:

```
{"type":"problem","grade":"A","kind":"SILENT-DROP","path":"src/net/packet.ext","line":123,"check":"if (len > rem) return;","source":"external input","reachable":"truncated packet from a peer","why":"The truncated packet is discarded and no counter, log or error records it."}
{"type":"problem","grade":"B","kind":"AMBIGUOUS-FAILURE","path":"src/net/parse.ext","line":40,"check":"int Parse(...)","returns":[42,45,48],"source":"external input","reachable":"any message from a peer","why":"Empty input, a truncated header and an unknown type id all return -1, so the caller skips the message without knowing which case occurred."}
{"type":"finding","path":"src/net/writer.ext","line":77,"check":"buf[pos++] = b;","what":"The write has no bounds check and runs past the buffer when the caller passes a zero-capacity writer."}
{"type":"keep","path":"src/net/reader.ext","line":42,"check":"if (n < 0) { overflow = true; return; }","reason":"The overflow flag is set here and read by every production consumer."}
{"type":"summary","candidates":218,"problems":21,"keep":10,"normal":187,"findings":2}
```

Field rules:

- `path` — repo-relative, forward slashes, a file from `OWN`. `line` — integer, 1-based.
- `check` — copied **verbatim** from the source at `line` (whitespace may differ). Shorten only by replacing a part with `...`; every remaining fragment must literally exist within ±2 lines of `line`. The script verifies this against the file.
- `grade` — `A`, `B` or `C`. `kind` — one of the problem kinds above. `source` — one of: `generated`, `module invariant`, `public API`, `external input`, `config`, `reflection`.
- `returns` — only for `AMBIGUOUS-FAILURE`, required there: at least 2 failing exits. An integer = a line in `path`; a `"path:line"` string = a line in another repo file.
- `reachable`, `why`, `what`, `reason` — one sentence each, plain text, facts only. Describe what happens; never say what to change.
- `problem` — one per check location. Same pattern in N places → N records.
- `finding` — a real defect outside the problem kinds, or outside the audit topic but noticed while reading. No grade, no kind, no recommendation. At most 10.
- `keep` — at most 10 records: legitimate checks most likely to be removed by mistake.
- Exactly one `summary` record, last. `candidates` = inventory size; `problems + keep + normal = candidates`; `findings` = number of finding records.

Write in English.
