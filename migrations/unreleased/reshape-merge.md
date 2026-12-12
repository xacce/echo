bump: minor

Bundle `matt-flow` 43: `run mattflow reshape` also splits a merge into dev planned before post-merge-tests and land
existed. A merge-dev task without the field `land` that has not started gets a post-merge-tests task and a land task
after it, as a plan makes them now; land heads the chain from then on, with its mode, suspension and keys. A merge-dev
task already merging finishes in the old shape.

On upgrade: `python _echo/echo.py run mattflow reshape`.
