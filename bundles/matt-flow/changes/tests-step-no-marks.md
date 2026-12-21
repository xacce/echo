bump: patch
A work's tests step leaves marked red tests out of its project follow-up runs: the fast and medium run and the picked tests both pass `tests --no-marked`, so a mark from another task never runs again as an ordinary project test. Needs tests api 6.
