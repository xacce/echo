bump: minor
`api.scope(root)` gives a runtime of the same set for another worktree of this clone (installed units reused, its local unit, settings and handlers loaded and isolated); `api.dispatch(argv, runtime=None)` runs a command in this process with the client's error mapping, leaving the runtime to its caller. `echo.boot.run` is the shared dispatch/error entry the client and units use.
