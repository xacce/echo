bump: patch
gh never deletes merged branches (no --delete-branch): gh 2.104 removes the slot worktree holding the branch. The work and chain branches are deleted by matt-flow itself, on origin and locally, only while they still point at the merged head.
Slots are released by their number from the main checkout, so a slot whose folder is gone never keeps its reservation.
A zero gh exit with the PR still open is a merge queue: blocked for a person.
