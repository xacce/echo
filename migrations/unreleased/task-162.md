bump: minor

Bundle `matt-flow` 47: no more squash. An owner check's PR is merged into the chain's branch, and the chain's PR into
dev, with `gh pr merge --merge`: a merge commit, so git holds the merged branch's head as an ancestor of the branch it
went into. Only the dev PR carries the merge-dev result as the body and `--match-head-commit`; both use
`--delete-branch`. A cleanup deletes a ref only at the head the PR really went in at (the merge commit's second
parent), with a remote lease and a guarded local `update-ref -d`; a ref that moved on is left, and a merge whose head
cannot be verified leaves its refs for a person. gh's own `--delete-branch` is not leased.

A project must, before its next owner check (a chain's first `accept` already merges into its branch):
- allow merge commits: a repository setting ("Allow merge commits"), not a branch one;
- turn off "Require linear history" and any merge queue on dev and on `chain/*`: `accept` merges the owner check's PR
  into the chain's branch with `--merge --delete-branch`, before `land` merges the chain's PR into dev. gh refuses
  both a linear history and `--delete-branch` with a merge queue; a protected chain fails there, earlier than at the
  dev PR.

Bundle `slots` 18: `slots release --expect-task TASK --expect-branch BRANCH` frees only that reservation (exit 3:
another task's or free; left untouched), so a stale matt-flow slot field never resets a new occupant.

    python _echo/echo.py bundle upgrade
