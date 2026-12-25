bump: patch
Reading the tasks while the clone's first command is still making their database (a status, the runner's live picture, an upkeep run) no longer fails with `no such table: tasks`: the tables appear all at once, and until then there is no store. An existing database is opened as before.
