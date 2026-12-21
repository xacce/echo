bump: patch
The Python adapter's automatic `jobs` size the group processes by the machine and the slots a run is split over: with `ECHO_TEST_SLOTS` counting N borrowed slots it runs at most cores / (N + 1) processes at once, at least 1 and at most 16 (a solo run is as before); an explicit `jobs` setting is still the override.
