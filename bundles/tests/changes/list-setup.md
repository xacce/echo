bump: minor
`tests list --json` gives each test its group's preparation as `setup`: the seconds the group's fixtures took once for all its tests in its last run (its reported setup, else its wall time beyond its tests'; 0 when unknown). api 4: the test sweep (tests-repair) adds it once per group to a batch's time and budget, so a fast test behind a long fixture is not killed as a timeout.
