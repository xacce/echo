bump: minor
Versions are a core concept now: `python _echo/echo.py version next|make [--bump B]` (nothing to release: exit 3)
and two triggers fired by `version make` on the staging branch: `echo:new-version VERSION BASE` (prepare; may
commit), then the core tags HEAD `v<version>` and pushes, then `echo:version-published VERSION COMMIT` (publish).
Optional: choose a scheme in `_echo/config.json`, `"versioning": {"scheme": "semver|calver|counter", "bump":
"scripts/<your bump script>.py"}` (semver is the default and needs `--bump` or the script), and bind your steps
with `python _echo/echo.py trigger add echo:new-version|echo:version-published scripts/<script>.py`. Nothing to do
otherwise.
