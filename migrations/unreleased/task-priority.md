bump: minor

A task has a priority: the field `priority`, an integer, 0 by default. When a place is free the runner picks among the ready tasks at random, weighted: each point multiplies the chance by 1.5 (within +-10), so a higher priority is taken more often and a lower one still gets its turn (a chance, not a strict order; before, the lowest id went first). Set it with `python _echo/echo.py run tasks field ID priority N` (or `add --field priority=N`), on a whole chain with `release ID --priority N` (every unfinished task of it), or in a plan file for `run mattflow plan`: `"priority"` on a task, or on the plan for every task without its own (and the tests-slow and chain-end tasks). A value that is not an integer is refused. `run tasks list` shows `pN`, `show` the field, Studio a tag; the plan-tasks skill and the knowledge tell agents about it.

The runner needs tasks 9 or newer (it says so and stops otherwise); both upgrade together.

    python _echo/echo.py bundle upgrade

Nothing else to do: tasks without a priority behave as before, except that equal priorities are no longer taken in id order.
