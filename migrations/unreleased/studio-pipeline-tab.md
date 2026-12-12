bump: minor

Bundle `studio` 15: a project's page has a Pipeline tab, the project's `echo status --json` laid out in four
columns, chains -> dev -> staging -> version. Each column is one block of the status: the chains in work, the
branches done and not in dev, the work in dev and not in a version, and the next version with its unreleased
migrations and the release card; every card shows its own state, detail and link, and each column ends with what
holds it. Studio gathers nothing: the tab runs the project's `echo status --json` and draws it. It refreshes when
the tab opens and on a Refresh button; no polling. It is the project page's first tab.

Nothing to do by hand: `python _echo/echo.py bundle upgrade`; the next runner start installs the new Studio page
into the user's folder.
