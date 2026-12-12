bump: minor

Bundle `matt-flow` 46: no more squash. An owner check's PR is merged into the chain's branch, and the chain's PR into
dev, with `gh pr merge --merge`: a merge commit, so git holds the merged branch's head as an ancestor of the branch it
went into. Only the dev PR carries the merge-dev result as the body and `--match-head-commit` (only the commit tested
lands); both use `--delete-branch`.

A project must, before its next owner check (a chain's first `accept` already merges into its branch):
- allow merge commits: a repository setting ("Allow merge commits"), not a branch one;
- turn off "Require linear history" and any merge queue on dev and on `chain/*`: `accept` merges the owner check's PR
  into the chain's branch with `--merge --delete-branch`, before `land` merges the chain's PR into dev. gh refuses
  both a linear history and `--delete-branch` with a merge queue; a protected chain fails there, earlier than at the
  dev PR. `land` (the old shape: merge-dev's finish) blocks at once with gh's reason.

    python _echo/echo.py bundle upgrade
