bump: minor

New core command `python _echo/echo.py new-version [--bump patch|minor|major] [--dry-run] [--resume VERSION]` and
triggers `echo:new-version` and `echo:version-published` (args `VERSION COMMIT`). Versions follow `versioning` in
`_echo/config.json`: `semver` (bump from `--bump` or a script, `{"scheme": "semver", "bump": "scripts/x.py"}`,
which prints the bump), `calver` (`YYYY.MM.DD.N`) or `counter`. The command prints the next version (stdout: the
version only); on the staging branch it tags HEAD `v<version>`, fires `echo:new-version` (subscribers may commit and
move the tag, never push), pushes the branch and the tag, then fires `echo:version-published`. Subscribers may run
again after a failure and must skip what they did. Nothing changes until a project sets `versioning`; to use it, add
the key and bind scripts with `python _echo/echo.py trigger add echo:new-version scripts/NAME.py`.

Bundle pr 7: the pre-push check also lets the staging branch through (`new-version` pushes it). Update it:

    python _echo/echo.py bundle upgrade pr
