bump: minor
Runner: a task type's `finish` runs in the background (the loop, other tasks and `take` go on); the heartbeat has a
thread of its own, so a long `prepare` or `finish` no longer makes the runner look gone. A task whose finish runs is
busy (tasks depending on it wait); `status` lists running finishes; `stop` waits for them; a restart reruns a finish
cut short. New runner setting `finish_minutes` (120). Type scripts: `finish` must bear a second run.
pr: `{"pr": {"gh_user": "NAME"}}` in _echo/config.json makes `pr open`/`verify` and matt-flow's merge act as that gh
account (GH_TOKEN from `gh auth token -u NAME`) without switching the user's active account. `pr open` no longer
takes a failing `gh pr view` for "no PR".

    python _echo/echo.py bundle upgrade

If gh's active account cannot reach the repo, add `"pr": {"gh_user": "<account with access>"}` to _echo/config.json.
