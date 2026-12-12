bump: minor

Bundle `studio` 15: a project's page opens on a Pipeline tab, the project's `echo status --json` laid out in its
three blocks: in work; done, not in dev; in dev, not in a version. Every card shows its own state, detail and link;
each block shows the summary and hold core gives it, and block 3 also shows core's heads/version/migrations line,
its commits, its migrations and the staging cards. Studio gathers nothing and words nothing: it runs the project's
`echo status --json` and draws it. It refreshes when the tab opens and on a Refresh button; no polling. It is the
project page's first tab, so an old link or bookmark without `?tab=` now opens Pipeline (`?tab=overview` still
opens Overview).

Core's `echo status --json` grew what the view needs, in the same unit: `not_in_dev` now carries `summary` and
`hold`, `in_dev` carries `where` (its heads/version/migrations line), and a reporter's `dev` item that names a
commit hangs on it as `commits[i].item` instead of a second card in `items`. The text output is unchanged.

Nothing to do by hand: apply the migration (an agent reads it), then `python _echo/echo.py bundle upgrade`; the
next runner start installs the new Studio page into the user's folder.
