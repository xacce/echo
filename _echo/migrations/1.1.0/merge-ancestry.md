bump: patch

Bundle `matt-flow` 48: a work's PR goes into its chain's branch with a merge commit, no longer a squash. A work's
branch may hold the dev branch (a sync) and the chain's; a squash brought their changes in without their commits,
and the next merge of the dev branch met them again as changes (more conflicts, and a merge sent back for a change
it held: problem 19). The check after a merge asks whether the result holds each side's change (merging it in
changes nothing), no longer whether a file ends as one side's version. The repository on GitHub must allow merge
commits (Settings, Pull Requests).

    python _echo/echo.py bundle upgrade
