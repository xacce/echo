bump: patch
`echo test` sizes the groups it runs at once by the machine and the slots a run is split over: when `ECHO_TEST_SLOTS` counts N borrowed slots it runs at most cores / (N + 1) groups at once, at least 1 and at most 16; a solo run is as before.
