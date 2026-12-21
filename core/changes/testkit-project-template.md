bump: patch
testkit: a test process builds one template per bundle combination without committing it and copies it for every
Project (its own store and an uncommitted git project that commits its own files); a project no longer copies every
artifact and runs git init per test. An explicit `under=` store is used as given, never replaced by a cached template.
A stand-in script run by `testkit.stand_in` gets the local unit's `api` in its globals, so it can dispatch real unit
commands in its own process (`api.dispatch`) instead of starting a client per command; `testkit.stand_registry(...,
in_process=True)` runs the stand-in model's script and the script unit command sessions in the agent client process
instead of spawning their commands.
