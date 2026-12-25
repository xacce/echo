# echo

A platform for coding agents in a git project: knowledge by tag and area, tasks and chains run by agents, slots,
tests, PRs, versions. Python 3.10+, git 2.31+; `gh` for PRs and releases.

echo lives on the machine (`ECHO_HOME`, default `~/.echo`); a project holds only its client and its own data:

| place | holds |
|---|---|
| `_echo/client/` | `echo.py` (the entry) and `echo.pin` (the echo this project runs on); written by `echo-install` |
| `_echo/local/` | the project's own unit: the units it requires, their settings, its own commands and contributions |
| `_echo/data/` | the units' data kept in git |

## Install

A new machine: `python get-echo.py` (an asset of every release on this repo's GitHub Releases). Then, in a project:

```
~/.echo/bin/echo-install init --release X.Y.Z      # a new project
~/.echo/bin/echo-install init --release X.Y.Z --light  # without git hooks and agent files
~/.echo/bin/echo-install import --release X.Y.Z    # once, a project on echo 1
~/.echo/bin/echo-install attach                    # a new clone of a project on echo 2
~/.echo/bin/echo-install use X.Y.Z                 # another version of echo
```

Run echo: `python _echo/client/echo.py <unit> <command> [args]`; `python _echo/client/echo.py context` says what is
there.

## Gates

`gates run` gives files and lines to every installed gate and makes one report of their answers: exit code 0 clean,
10 violations, 11 incomplete. `gates run Assets/Foo.cs:120-164` checks these lines, `--changed-from main` the changed
files, `--all` everything. The project requires the kinds of gate it wants: `script-gates` (scripts, no agents and
no login) and `llm-gates` (prompts, it brings `agents`); a bundle can bring validators too.

A script validator is two files in `_echo/local/script-validators/`. `meta.json`:

```json
{"description": "Every asset has its .meta", "kinds": ["no-meta"], "grades": ["A"], "exclude": ["**/*.meta"]}
```

`meta.py`:

```python
import json
import sys

given = json.load(sys.stdin)
for entry in given["entries"]:
    path = entry["path"]
    if path.startswith("Assets/") and path + ".meta" not in given["all_files"]:
        print(json.dumps({"path": path, "kind": "no-meta", "grade": "A", "why": "its GUID differs on every machine"}))
```

A prompt validator is two files in `_echo/local/llm-gates/`. The prompt says only what to look for: every agent is
also told the lines to check, the output format and the words of the `.json`. `lost-errors.md`:

```markdown
Find the errors that are caught and never reach the caller or the log.
```

`lost-errors.json`:

```json
{"kinds": ["LOST-ERROR"], "grades": ["A", "B"], "sources": ["external input"], "extensions": [".cs", ".rift"]}
```

What to check, and when, is the project's to say. Its own picker is a command in `_echo/local/src/picker.py`, here
another seventh of the code every day (`python _echo/client/echo.py local today`):

```python
import datetime

from echo_ext.gates import gates


def today(api, argv):
    files = [f for f in api.git("ls-files", "-z", "Assets").split("\0") if f.endswith((".cs", ".rift"))]
    report = gates.run(api, files[datetime.date.today().weekday()::7])
    for v in report["violations"]:
        print(f"{v['path']}:{v['line'] or 1}: {v['grade']} {v['kind']}: {v['why']}")
    for u in report["unchecked"]:  # a run with one of these is incomplete: exit code 11
        print(f"not checked: {u['path'] or u['validator'] or u['by']}: {u['why']}")
    return report["exit"]
```

with this in `_echo/local/unit.json`:

```json
{
 "requires": {"gates": ">=3", "script-gates": ">=1", "llm-gates": ">=1"},
 "commands": {"today": "picker:today"}
}
```

None of this makes tasks. A project that wants what is found repaired by agents and landed in dev adds `upkeep-tasks`
(the chains), `upkeep` (a ready picker) and `upkeep-auto` (the runner calls it).

## This repo

`core/` and `bundles/<name>/` are units, one template each (`unit.json`, `src/`, `tests/`, `changes/`, ...). The
contracts: `core/src/spec/`. A change to a unit carries a note in its `changes/` (`bump: major|minor|patch`, then the
text).

- `python core/src/client.py --from . <command>`: run this tree's echo.
- `python core/src/client.py --from . test [unit ...]`: the units' tests and their dependents'.
- A version: `versions make` on the staging branch (the version from the notes, the tag); the owner publishes it with
  `python _echo/client/echo.py release`.
