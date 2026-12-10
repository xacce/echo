bump: patch

matt-flow with tiers and the dev branch: a `sync` task (`run tasks chain ID sync`) gets the tier senior (`default_tier` in tasks.d) and pulls the dev branch (`branches.dev` in _echo/config.json; the setting `mattflow.dev` is no longer read). A plan's `priority` also goes to the chain's merge-dev task. A refused PR of a work task goes back to its agent again (a merge-dev function of the same name hid it).

A sync task made before this upgrade and still open, without a model: `python _echo/echo.py run tasks field ID tier senior`. A project that set `mattflow.dev`: move it to `"branches": {"dev": "NAME"}` in _echo/config.json.
