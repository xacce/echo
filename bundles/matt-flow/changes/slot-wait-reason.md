bump: patch
A step that gets no slot waits with slots' own line (`slots.wait_reason`, slots 4) instead of the fixed "all slots are taken": the runner's wait reason names each slot, an unprepared one with its refused preparation and its next try.
