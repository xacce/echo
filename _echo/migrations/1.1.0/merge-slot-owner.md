bump: patch

Bundle `matt-flow` 51: a chain's merge slot is reserved under the chain (`merge-chain/NAME`), no longer under the
merge-dev task's id. A merge with conflicts, handed to the task merge-dev spawns, then freed its slot under the wrong
name: the slot kept the chain's branch, and land retried the branch's deletion on a growing wait until it was
blocked. A slot that still holds the chain's branch now counts as not freed, whatever the release answers.

    python _echo/echo.py bundle upgrade
