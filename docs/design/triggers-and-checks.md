# Triggers and script checks

Status: implemented (see README); the open questions below are still open.
See also [overview.md](overview.md): bundles deliver scripts and bindings; for the project they are then its own.

## Idea

Validation scripts are written in Python. Each script answers OK or an error, nothing else.
All scripts run through one entry point, `echo.py`. Scripts are attached to **triggers**.

Scripts are independent of each other and of echo. Each one decides by itself what and how it checks,
including the scope: only the files in the commit, or the whole repo. A script may ship with echo or be
written for one project. The consumer decides which script goes on which trigger, and adds their own
scripts the same way as echo's. Echo only finds the scripts of a trigger, runs them, collects the errors
and fails the trigger if there is at least one.

## Triggers

A trigger is a new concept in echo. For now only git hooks are supported.
Any hook can run any script, and one script can sit on several hooks.

Trigger names carry a prefix to leave room for other kinds later: `git:pre-commit`, `git:commit-msg`, ...

## Layout (proposed)

- Scripts: `_echo/checks/*.py`.
- Binding: `_echo/triggers.txt`, one line per binding, optional arguments after the script:

  ```
  git:pre-commit checks/max_file_lines.py 800
  git:pre-commit checks/max_assembly_lines_unity.py 10000
  ```

  Scripts and bindings are kept apart, which is what gives "any hook, any script".

## Script contract (proposed)

- Runs from the repo root.
- Gets the hook's arguments and stdin (e.g. the message file for `commit-msg`), plus the arguments
  from `triggers.txt`.
- Exit code 0 means OK; anything else is an error, and the script's output is the error text.

## Run (proposed)

- `echo.py trigger git:<hook>` runs every script bound to the trigger, then prints all errors at once.
  One error fails the hook.
- `echo.py trigger install` writes stub hooks that call `echo.py trigger git:<hook>`.
  Respects `core.hooksPath`.
- An existing hook is not overwritten: the stub calls it first, then echo's scripts.

## Bundles changed: a state, not a range

`echo:bundles-changed` must reach every machine whose bundles changed, however git got there. A git range
(post-merge `ORIG_HEAD..HEAD`, post-checkout `old..new`, the post-commit of a merge) misses a squash merge,
`reset --hard` and a fresh clone, so echo compares states instead:

- The state is `git ls-tree HEAD -- _echo/bundles.json _echo/bundles`: the record's blob and the sources' tree.
  `ls-tree`, not `rev-parse HEAD:<path>`: a path HEAD lacks is no line rather than a failure; no HEAD fails, and
  then nothing fires and nothing is written.
- The last state seen is kept per worktree in `git rev-parse --git-path echo-bundles-seen`.
- echo's own stubs (`post-merge`, `post-checkout`, `post-commit`) compare the two in shell only, so the same state
  starts no Python; when they differ, or no state was seen yet (an existing worktree's first run fires once), the
  stub fires `echo:bundles-changed` and writes the new state only if it passed. A failure is printed, git never fails,
  and the next check fires again.
- The core runs the same check in Python (`triggers.fire_if_bundles_changed`, byte for byte the same value) at the
  start of every echo command but `trigger` (the stubs' own call; `trigger check` runs it alone), for what runs no
  hook: `reset --hard`, a fresh clone, a project whose `core.hooksPath` holds the team's hooks. The first command in
  a new clone or worktree waits for the scripts (the tests bundle's `deps`, say). A `triggers.txt` that cannot be read
  is one failure of the check, never of the command.
- The agent's hook (`hook session`, and `run catalog hook` that the agents bundle calls for its index) is killed by
  its caller after a while, which would leave the lock for an hour and the agent with no index: it compares the state
  only, and with a change pending starts `trigger check` detached (`DETACHED_PROCESS` / `start_new_session`), prints
  the index at once and says nothing of a failure; the next echo command says it, and it fires again until it passes.
- A run claims `echo-bundles-seen.lock` next to the state (`O_EXCL`; the stub's `set -C`): a second check while one
  runs starts nothing. A lock older than an hour is a run that died; Python takes it over, the stub never does.
- The path comes from plain `--git-path`, resolved against the top level as `hooks_dir` is (`--path-format` needs git
  2.31).
- Scripts on it are idempotent: committing a change made by `bundle install|upgrade|remove` (which fires it itself)
  fires it again.

## Built-in checks (shipped with echo, copied by `install`)

1. **File length**: a file is at most 800 lines. Limit is an argument.
2. **Assembly length**: an assembly is at most 10 000 lines in total. Limit is an argument.
   What an assembly is depends on the language, so there is one script per language:
   - C# in Unity: a folder with an `.asmdef` plus its subfolders, except those with their own `.asmdef`.
     Files outside any `.asmdef` belong to `Assembly-CSharp`.
   - C# outside Unity: the same, by `.csproj`.
   - Rust: a crate, i.e. a folder with `Cargo.toml`; count `.rs` under `src/`.

