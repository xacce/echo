bump: minor

New core setting `branches` in `_echo/config.json`: `{"branches": {"dev": "NAME", "staging": "NAME"}}`. The dev
branch is what `pr start`, `pr open`, slots, `tests --task` and matt-flow chains start from and go into; the staging
branch is the publishing one: it is only read and validated for now, nothing uses it until the release step is
built, so a project that sets a dev branch apart from main gets no way to bring work from dev to main yet. Both
default to the repo's main branch: a project that sets nothing works as before. A branch must exist on origin
(`pr start`, `slots reserve` and new chains say so and print the `git push` that creates it); the setting takes only
`dev` and `staging`, and names are checked. The pre-push check lets the dev branch through like main (a broken
`branches` setting never blocks a push). Update the core first (`python echo.py install .`), then the bundles:
older core with these bundles stops with a message saying so.

    python _echo/echo.py bundle upgrade

Nothing else to do; to use a separate dev branch, create it on origin and set `branches.dev`.
