bump: patch

Bundle `matt-flow` 44: a merge (merge-dev, sync) whose `regenerate` files are left in conflict together with other
files takes one side of them at once (the chain's), instead of leaving git's conflict markers until the sources are
settled. Their commands (echo's own repo: `python echo.py install .`, which reads `_echo/bundles.json` first) and the
agent's run of them crashed on the markers (problems 17, 18). They are still made again after the sources.

    python _echo/echo.py bundle upgrade
