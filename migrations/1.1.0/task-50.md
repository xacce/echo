bump: minor

A task of a hand-in type is done only after its type's finish passed (runner 21, tasks 17, matt-flow 26; matt-flow's
types are hand-in types). The agent's `run tasks move ID done` in its run hands it in: it stays in `work` (`show` says
`handed in`, `list` marks `[handed in]`), the agent is stopped `handin_seconds` (60) after, the finish runs; passed,
the runner moves it to done; failed, it is blocked with a problem. Dependents start after the finish. A start runs
the finish of a hand-in cut short by a stop. Other types keep the old order. `run runner stop` also kills an agent's
processes found by its session id (not codex's); an agent of a run that is over is refused any change.
Problems 4 asks git for the main checkout once per folder in a process (the runner asked at every launch).

Steps:
1. `python _echo/echo.py bundle upgrade` (runner, tasks, matt-flow, problems together: runner 21 refuses an older tasks bundle).
2. Restart a running runner: `python _echo/echo.py run runner stop`, then `python _echo/echo.py run runner start --detach`.
3. Optional, a project with type scripts of its own: make a `finish` that works only on `task["status"] == "done"`
   also work when `task.get("handed_in")` is set (the task is in `work`), then name the type in its tasks.d file:
   `"hand_in": ["TYPE"]`. Not before: the runner would move a task its finish skipped to done.
