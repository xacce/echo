bump: minor

A task the runner runs is done only after its type's finish passed (runner 18, tasks 15, matt-flow 21). The agent's
`run tasks move ID done` in its run hands the task in: it stays in `work` (`run tasks show` says `handed in`, `list`
marks it `[handed in]`), the session ends (the agent is stopped `handin_seconds`, 60, after the hand-in), the type's
finish runs and, when it passes and leaves the task in work, the runner moves it to done (`done` in `run runner log`).
A failing finish blocks the task. A finish that moves the task itself (back to the agent, blocked) works as before.
Dependents start when the task is done, so after its finish. A start of the runner runs the finish of every hand-in
cut short by a stop. `run runner stop` also kills an agent's processes found by its session id, and an agent of a run
that is over (stopped, ended) is refused any change of a task. A move without a runner run (a person) is as before.

Steps:
1. `python _echo/echo.py bundle upgrade` (runner, tasks, matt-flow together: runner 18 refuses an older tasks bundle).
2. Restart a running runner: `python _echo/echo.py run runner stop`, then `python _echo/echo.py run runner start --detach`.
3. Only a project with task type scripts of its own (`types` in its own `_echo/scripts/tasks.d/*.json`): a `finish`
   that does its work only when `task["status"] == "done"` must also do it when `task.get("handed_in")` is set (the
   task is in `work` then). matt-flow's types do so already.
