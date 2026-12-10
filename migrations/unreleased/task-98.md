bump: minor

New core command `python _echo/echo.py new-version [--bump patch|minor|major] [--dry-run]` and trigger
`echo:new-version` (args `VERSION COMMIT`). Versions follow `versioning` in `_echo/config.json`: `semver` (bump from
`--bump` or a script, `{"scheme": "semver", "bump": "scripts/x.py"}`, which prints the bump), `calver`
(`YYYY.MM.DD.N`) or `counter`. The command prints the next version; on the staging branch it tags HEAD
`v<version>`, fires `echo:new-version` and pushes the tag. Nothing changes until a project sets `versioning`;
to use it, add the key to `_echo/config.json` and bind release steps with
`python _echo/echo.py trigger add echo:new-version scripts/NAME.py`.
