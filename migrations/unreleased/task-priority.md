bump: minor

A task has a priority: the field `priority`, an integer from -10 to 10, 0 by default. When a place is free the runner draws a priority level among the ready open tasks at random (each level weighs 1.5 ** priority, whatever the number of tasks in it), then takes the lowest id of that level: a higher priority is taken more often, a lower one still gets its turn; equal priorities go by id as before. Sessions to continue and `repeat` tasks still go first, whatever their priority.

Set it with `run tasks field ID priority N`, `add --field priority=N`, `release ID --priority N` (every unfinished task of the chain, all or none; replaces a priority set before; 0 removes the field) or `"priority"` on a task or the plan in a `run mattflow plan` file. `list` shows `pN`, Studio a tag.

`priority` is now a reserved field: anything but an integer from -10 to 10 is refused. A project using `priority=high` or the like gets the error on its next write: rename it (`field ID NAME VALUE`, then `field ID priority --remove`). Old or imported values stay, count as 0, and `list` and `show` flag them as ignored.

The runner and matt-flow need tasks 9 or newer (the runner says so and stops otherwise); upgrade together.

    python _echo/echo.py bundle upgrade
