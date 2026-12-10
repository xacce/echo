bump: minor
Versions are a core concept now: `python _echo/echo.py version next|make [--bump B]` and the trigger
`echo:new-version` (args `VERSION COMMIT`), fired by `version make` on the staging branch after it tags
`v<version>`. Optional: choose a scheme in `_echo/config.json`, `"versioning": {"scheme": "semver|calver|counter",
"bump": "scripts/<your bump script>.py"}` (semver is the default and needs `--bump` or the script), and bind your
release steps with `python _echo/echo.py trigger add echo:new-version scripts/<script>.py`. Nothing to do otherwise.
