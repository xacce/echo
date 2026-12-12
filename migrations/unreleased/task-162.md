bump: minor

Bundle `matt-flow` 44: no more squash. An owner check's PR is merged into the chain's branch, and the chain's PR
into dev, with `gh pr merge --merge` (a merge commit, the merge-dev result as its body, `--match-head-commit` and
`--delete-branch`): git then holds the merged branch's head as an ancestor of the branch it went into, not one
squashed commit with no ancestry.

A project must allow merge commits before its next chain ends, or the merge is refused: on GitHub, the dev branch's
protection (or ruleset), "Require linear history" off and "Allow merge commits" on. gh then says "Merge commits are
not allowed on this repository." and merge-dev blocks at once for a person.

    python _echo/echo.py bundle upgrade
