bump: patch
testkit: a test process builds one template per bundle combination without committing it and copies it for every
Project (its own store and an uncommitted git project that commits its own files); a project no longer copies every
artifact and runs git init per test. An explicit `under=` store is used as given, never replaced by a cached template.
