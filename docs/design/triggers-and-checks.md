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

## Built-in checks (shipped with echo, copied by `install`)

1. **File length**: a file is at most 800 lines. Limit is an argument.
2. **Assembly length**: an assembly is at most 10 000 lines in total. Limit is an argument.
   What an assembly is depends on the language, so there is one script per language:
   - C# in Unity: a folder with an `.asmdef` plus its subfolders, except those with their own `.asmdef`.
     Files outside any `.asmdef` belong to `Assembly-CSharp`.
   - C# outside Unity: the same, by `.csproj`.
   - Rust: a crate, i.e. a folder with `Cargo.toml`; count `.rs` under `src/`.

