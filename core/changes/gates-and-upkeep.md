bump: minor
What a project that already uses echo will notice after `echo-install use`. Nothing in the project has to be edited, with one exception (the last point):

- The limits units (`file-limits`, `dotnet-limits`, `rust-limits`, `unity-limits`) bring two new units along, `gates` and `script-gates`. `echo check` and the commit hook answer as before; new is only the command `gates run`.
- `analysis` is deprecated. It keeps working as before, its gate on `pr open` too, and no date of removal is set. How to move to its successor by hand: the note of `analysis` below.
- A chain of matt-flow released before the upgrade waits once its branch has the new pin, as after every release that raises a unit's api. `tasks status` names the command that lets it go on: `python _echo/client/echo.py tasks chain N build`.
- A call to an agent may wait up to 20 seconds (was 5) for a slower CLI before it goes to one that is ready.
- matt-flow words its answer to red tests in a new order: the approach first, then what failed.
- matt-flow has a new task type, `critic`. A project whose own unit gives a task type by that name has to rename it: until then every `tasks` command refuses, naming both.

New, and off until the project asks for it:

- `gates`: one command, one report and one exit code for every check on given files and lines. `script-gates` runs checks that are scripts, `llm-gates` checks that are prompts, `defensive-checks` is the first ready prompt.
- `upkeep-tasks` checks a selection of dev and has agents repair what is found, `upkeep` picks the selection, `upkeep-auto` lets the runner call it.
- The plan critic of matt-flow (setting `critic`): the first task of a chain checks the plan against the user's words and the code before anything is built.

Fixed: a task whose agent is only busy no longer sleeps until the quota date of another agent.
