bump: patch
A step that gets no slot waits with slots' own line (`slots.wait_reason`, slots 4) instead of the fixed "all slots are taken": the runner's wait reason names each slot, an unprepared one with its refused preparation and its next try.
A sync step that meets a slot waiting out its pause waits too (`slots.waits_for_preparation`) instead of preparing a worktree of its own, which would be refused the same way; when every slot is held it still takes its own worktree.
