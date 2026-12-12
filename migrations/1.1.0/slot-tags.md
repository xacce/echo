bump: minor

slots 17, arc 2: a slot carries any number of tags. `slot_tags` in _echo/config.json maps a tag to "all" or a list of slot numbers (it was a count of the last slots); the tasks' tag is Work (was TaskRunner): every slot carries it unless `slot_tags` names its slots; ARC's tag is ARC (was TestsOnly). A slot shared by tags goes to whoever reserves it first.
If `_echo/config.json` has `slot_tags` in the old form ({"TestsOnly": N}): replace it with `run slots tags TestsOnly none`, then `run slots tags ARC all` (or the slots you want ARC to use) and, to keep some slots ARC's only, `run slots tags Work 1-K` (K: the slots the tasks keep). Commit `_echo/config.json`. Otherwise nothing to do.
