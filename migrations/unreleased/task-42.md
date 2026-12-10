bump: minor

matt-flow: the stage `human-check` is now `owner-check` (an agent reads the work as its owner; no person is involved), and a work task's notes section `human check` is now `owner notes`. Behaviour is the same. The tests bundle (8 -> 9) reads a run journal that holds records of another shape without failing. A tasks.d file or a project script that names `human-check` must say `owner-check`.

Stop the runner first: one that finds an open task of an unknown type runs it without its steps and reports nothing, so its work PR never merges. Start it again at the end only if it was running (`run runner status`).

    python _echo/echo.py run runner stop
    python _echo/echo.py bundle upgrade

Retype each open check (`run tasks list --type human-check`) with status draft, open, work, repeat or blocked (a blocked one stays blocked). Done and dropped checks stay as they are.

    python _echo/echo.py run tasks edit ID --type owner-check

Only work tasks whose retyped check still has a round to go need the notes moved: copy the section `human check` (`run tasks show WORK_ID`) to `owner notes` and remove the old one. Notes of finished rounds can stay.

    python _echo/echo.py run tasks section WORK_ID "owner notes" "TEXT"
    python _echo/echo.py run tasks section WORK_ID "human check" --remove

Then `python _echo/echo.py run runner start --detach`, if it was running before.
