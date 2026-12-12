bump: minor

Bundle `matt-flow` 45: no more squash. An owner check's PR is merged into the chain's branch, and the chain's PR into
dev, with `gh pr merge --merge`: a merge commit, so git holds the merged branch's head as an ancestor of the branch it
went into, not one squashed commit with no ancestry. Only the dev PR carries the merge-dev result as the merge
commit's body and `--match-head-commit` (only the commit tested lands); both use `--delete-branch`.

A project must, before its next chain ends:
- allow merge commits: a repository setting ("Allow merge commits"), not a branch one;
- turn off "Require linear history" on the dev branch and on `chain/*`: the owner check's PR is merged into the
  chain's branch first, in `accept`, so a protected chain fails there earlier than at the dev PR. The chain's PR
  into dev is merged by `land` (a chain of the old shape: by merge-dev's own finish), whose refusal blocks at once
  with gh's reason.

gh says "Merge commits are not allowed on this repository." or "This repository requires a linear history." for the
two settings. A dev branch that requires a merge queue cannot be merged with `--delete-branch` (gh refuses before
merging); that refusal blocks at once too, and a person merges the PR or turns the merge queue off.

    python _echo/echo.py bundle upgrade
