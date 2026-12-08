bump: patch

# matt-flow 3: hand-in notes and merging from a slot

- A hand-in note (`commit`, `tests`, `pr`) is removed from the task once its step passes, so a later human check
  does not read it as still to do. The `commit` note says that build output and caches go to .gitignore.
- Accepting a work task frees its slot before `gh pr merge --delete-branch`: gh failed to delete the local branch
  while the slot had it checked out and the check was blocked although the PR was merged. A merge gh reports as
  failed while GitHub shows the PR as MERGED counts as merged.
