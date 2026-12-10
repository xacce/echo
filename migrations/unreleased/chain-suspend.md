bump: minor

`python _echo/echo.py run tasks chain ID suspend` puts a whole chain out (ID: its root or any task in it): the runner starts no task and no next step of it, a task already running finishes its current step and waits, statuses stay. `chain ID resume` continues. A task added to a dynamic chain is of the chain and held too. `release ID --suspended` releases a chain that starts out suspended; `run tasks chains [--suspended]` lists the chains going. `list`, `show`, `run runner status`, Studio and `run slots status` show the suspension. The database gets the tables `suspended` and `joined` by itself.

Also, a runner fix that applies to every project: a `work` task whose session ended unfinished got its reminder only in memory, so a runner restart lost it and the task sat in `work` for good; after the restart it is reminded again (the three-in-a-row limit still counts the earlier sessions).

The runner needs tasks 10 or newer (it says so and stops otherwise); both upgrade together.

    python _echo/echo.py bundle upgrade

A chain put out by hand before (its open tasks moved back to draft) stays drafts. To run it: `python _echo/echo.py run tasks release ROOT` (ROOT: the chain's last task; `--dynamic` if it must grow). To keep it released but out: `python _echo/echo.py run tasks release ROOT --suspended`, then `chain ROOT resume` when it should start; the runner need not be stopped.
