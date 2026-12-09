bump: minor

`python _echo/echo.py run tasks chain ID suspend` puts a whole chain out (ID: its root or any task in it): the runner starts no task and no next step of it, a task already running finishes its current step and waits, statuses stay. `chain ID resume` continues. `list`, `show`, `run runner status`, Studio and `run slots status` show the suspension. The database gets the table `suspended` by itself.

    python _echo/echo.py bundle upgrade

A chain put out by hand before (its open tasks moved back to draft) stays drafts. To run it: `python _echo/echo.py run tasks release ROOT` (ROOT: the chain's last task; `--dynamic` if it must grow). To keep it released but out: `python _echo/echo.py run runner stop`, `run tasks release ROOT`, `run tasks chain ROOT suspend`, start the runner again (no gap in which the runner takes the tasks).
