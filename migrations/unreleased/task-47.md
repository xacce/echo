bump: minor

Exclusion keys (docs/design/exclusion.md): tasks and chains that hold the same key never run at the same time. Keys
come from a task type in tasks.d (`"exclusive": {"TYPE": ["KEY"]}`), the task field `exclusive`,
`run tasks chain ID exclusive KEY...`, `run tasks release ID --exclusive KEY` and a mattflow plan's `"exclusive"`
(plan or task). A task hands its key over to a task depending on it with the same key, with no gap between them.
The runner starts, repeats or continues no task whose key is held elsewhere; `run tasks list|show` say `waits for KEY
held by #N`, `run tasks exclusive` lists held keys, Studio shows a tag.

Run `python _echo/echo.py bundle upgrade` (tasks 15, runner 18, matt-flow 21, studio 13). The runner needs tasks 15
and says so otherwise. The store gets a new table on its first open; nothing to do by hand. Nothing changes for a
project that declares no key.

A task in `work` from before the upgrade holds its keys from its runs in the runner's table (the runner logs
`started` from now on). A runner restarted after the upgrade sees the same held keys: they are read from the store.
