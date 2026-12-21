bump: patch
The tests step passes `--base` explicitly for owner recording, runs and groups (no more `ECHO_PR_BASE`). A work's tests step leaves marked red tests out of its project follow-up runs: the fast and medium run and the picked tests both pass `tests --no-marked`, so a mark from another task never runs again as an ordinary project test. Needs tests api 6.
