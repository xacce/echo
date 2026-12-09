bump: patch
plan-tasks derives the unit of work (one result, one check, its reach in the code) and agrees it with the user before slicing; every task is one unit, bigger ones split, smaller ones merged. `tasks.plan` knowledge says the same.

    python _echo/echo.py bundle upgrade
