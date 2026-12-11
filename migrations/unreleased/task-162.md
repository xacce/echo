bump: patch

Bundle `matt-flow` 26: no more squash. An owner check's PR is merged into the chain's branch, and the chain's PR
into dev, with `gh pr merge --merge` (a merge commit, the merge-dev result as its body, `--match-head-commit` and
`--delete-branch` kept): git now holds the merged branch's head as an ancestor of the branch it went into, instead
of a single squashed commit and no ancestry. Nothing changes for you to run; update the bundle:

    python _echo/echo.py bundle upgrade
