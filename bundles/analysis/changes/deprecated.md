bump: minor
`analysis` is deprecated. It works as before (the PR gate, `configure.analysis`, the commands and their exit codes, own profiles in `_echo/local/analysis-profiles/`, the built-in `defensive-checks` and its file ids), nothing has to be done and no date of removal is set. Its successor is `gates run` with the validators of `llm-gates`.

## Moving by hand, when you want to

The units a project runs are those of `_echo/client/echo.pin`, and only `echo-install use` rewrites it from `requires`: **nothing changed in `requires` counts before you run it** (steps 5 and 7). Until then added units make echo's commands fail ("the set does not hold together") and removed ones keep working, gates included.

1. Require in `_echo/local/unit.json`: `llm-gates` for own profiles, `defensive-checks` for the built-in one.
2. Own profiles: copy `<name>.md` and `<name>.json` from `_echo/local/analysis-profiles/` to `_echo/local/llm-gates/`, unchanged.
3. The built-in profile: a `disable` or `override` of `analysis:analysis-profiles/defensive-checks.md` (or `.json`) becomes one of `defensive-checks:llm-gates/defensive-checks.md` (`.json`). An override keeps its file and its `base`.
4. Settings, from `configure.analysis` to `configure.llm-gates`:

| `analysis` | `llm-gates` |
|---|---|
| `models`, `max_lines`, `parallel`, `retries`, `timeout` | the same names; `max_lines` counts the lines asked for |
| `analyses[].profile` and `.name` | `validators.<name>`, where the name is the profile's file name and what `--only` takes. Two analyses of one profile need two copies of it, under two names |
| `analyses[].paths`, `.exclude`, `.models`, `.notes` | `validators.<name>.paths`, `.exclude`, `.models`, `.notes`. Case counts in a pattern on every system |
| `analyses[].block` | none: every violation makes `gates run` exit 10; filter by grade in your own gate (below) |

Every installed validator runs, also one with no settings (on every source file): give it `paths`, or `"off": true`.

5. Apply: run `echo-install use` in the project with the version it is already on, and commit what it changed. The `from` entries of `echo.pin` name that version:

| `from` | command |
|---|---|
| `release:X.Y.Z` | `~/.echo/bin/echo-install use X.Y.Z` |
| `git:URL@SHA` (installed from a commit) | `~/.echo/bin/echo-install use commit SHA --repo URL` |

6. Commands:

| `analysis` | `gates` |
|---|---|
| `analysis run` | `gates run --all` |
| `analysis run --only NAME` | `gates run --all --only NAME` |
| `analysis run --changed-from BASE` | `gates run --changed-from BASE` (uncommitted and new files too) |
| `analysis run --out DIR` | `--out DIR` |
| `analysis split`, `merge`, `profiles` | none |

`gates run` runs every kind of gate that is installed. It exits 0 (clean), 10 (violations) or 11 (incomplete), where `analysis run` exits 0 also with problems and 1 when the run is not trusted. Its report does not print `guidance`; findings and keeps stay in the outputs of the jobs. Problems are one when validator, file, line and kind are equal (`analysis`: file and line).

7. Leave `analysis`: remove it from `requires`, with `configure.analysis` and every `disable` and `override` of its ids, and run the command of step 5 again. Until then both gates and both commands work side by side. What came only with `analysis`, `pr` and `catalog` among it, leaves with it: require what you still use.

## A gate on `pr:before` is not provided

Nothing of `gates` or `llm-gates` refuses a PR. To have that, the project writes its own on the exported module `gates`, then runs the command of step 5. In `_echo/local/unit.json`:

```json
"requires": {"defensive-checks": ">=1", "gates": ">=1", "pr": ">=1"},
"contrib": {"pr:before": [{"id": "review", "run": "review:gate"}]}
```

and `_echo/local/src/review.py`:

```python
from echo_ext.gates import gates


def gate(api, payload):
    doc = gates.run(api, changed_from=payload["base"], only=["defensive-checks"])
    bad = [f"{v['path']}:{v['line']}: {v['grade']} {v['kind']}: {v['why']}"
           for v in doc["violations"] if v["grade"] == "A"]
    bad += [f"not checked: {u['why']}" for u in doc["unchecked"]]
    if bad:
        raise api.Refuse("\n".join(bad + [f"full report: {doc['report']}"]))
```

This one refuses on any grade A problem of a changed file; the gate of `analysis` refuses only on a changed line.
