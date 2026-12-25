bump: patch
A run split over borrowed slots tells each adapter call how many slots it borrowed (`ECHO_TEST_SLOTS`, 0 when the run stays in its folder), so the adapters share the machine's cores among the parts instead of each using all of them.
