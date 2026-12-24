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

## This repo

`core/` and `bundles/<name>/` are units, one template each (`unit.json`, `src/`, `tests/`, `changes/`, ...). The
contracts: `core/src/spec/`. A change to a unit carries a note in its `changes/` (`bump: major|minor|patch`, then the
text).

- `python core/src/client.py --from . <command>`: run this tree's echo.
- `python core/src/client.py --from . test [unit ...]`: the units' tests and their dependents'.
- A version: `versions make` on the staging branch (the version from the notes, the tag; its local `versions:published`
  handler publishes the GitHub Release); `python _echo/client/echo.py release [VERSION]` finishes or republishes a tag
  by hand, behind the owner's gate.
