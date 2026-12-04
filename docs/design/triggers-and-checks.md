# Triggers and script checks (design draft, not implemented)

Status: under discussion. Nothing here is in the code yet.

## Idea

A project writes validation scripts in Python. Each script answers OK or an error, nothing else.
All scripts run through one entry point, `echo.py`. Scripts are attached to **triggers**.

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

## Open questions

- What a commit checks: only files in the commit and the assemblies they touch (does not block work
  in projects that already have long files, but old ones stay), or the whole repo (catches everything,
  but commits fail until old files are split). Leaning to the first.
